"""Bounded, FD-anchored independent frontend bytes (cold stdlib import).

This is a cooperative filesystem boundary, not a native-code OS sandbox. No
source path is reopened to read bytes after checking it: reads and writes use
held descriptors, with namespace and metadata checks before and after. Failure
retains the partial destination for the controller's existing lease recovery.
"""
from __future__ import annotations

from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
import os
from pathlib import Path
import signal
import stat
import sys
import threading

MAX_ENTRIES = 64_000
MAX_DEPTH = 32
MAX_FILE_BYTES = 268_435_456
MAX_TOTAL_BYTES = 1_073_741_824
# Per resolution, including ordinary components, '.' and '..', not just links.
MAX_LINK_STEPS = 256
# Also bound enumeration of entries which are deliberately not materialized.
MAX_SCANNED_ENTRIES = 128_000
MAX_LINK_TEXT_BYTES = 4_096
READ_CHUNK_BYTES = 1_048_576

_ERROR = 'E2E_CONTROL: invalid or changed frontend copy context'
_SOURCE_EXCLUDED = frozenset({
    'node_modules', '.git', '.next', 'out', 'test-results',
    'playwright-report', '.DS_Store',
})
_BROWSER_CACHE = ('node_modules', '.cache', 'ms-playwright')
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_DIR_FLAGS = _READ_FLAGS | os.O_DIRECTORY
# RDWR permits byte verification on the descriptor we actually created, without
# reopening a destination path. No writable descriptors escape the copy call.
_CREATE_FLAGS = os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_NONBLOCK


def _require(condition: bool) -> None:
    if not condition:
        raise RuntimeError(_ERROR)


def _identity(info: os.stat_result) -> tuple[int, int, int]:
    return info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode)


def _fingerprint(info: os.stat_result) -> tuple[int, ...]:
    # Reads can legitimately change atime; none of these fields should change.
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _same(left: os.stat_result, right: os.stat_result) -> bool:
    return _fingerprint(left) == _fingerprint(right)


def _owned(info: os.stat_result, kind: int) -> None:
    _require(info.st_uid == os.getuid() and stat.S_IFMT(info.st_mode) == kind)


def _name_info(parent_fd: int, name: str) -> os.stat_result:
    return os.stat(name, dir_fd=parent_fd, follow_symlinks=False)


@contextmanager
def _stable() -> Iterator[None]:
    """Defer owner interrupts only across bookkeeping/proof/restore/close.

    This is NOT a lock against raw close/dup2 by another thread. The controlled
    pre-spawn caller must keep these short windows free of external FD mutators.
    """
    _require(threading.current_thread() is threading.main_thread()
             and hasattr(signal, 'pthread_sigmask'))
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT, signal.SIGTERM})
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


@dataclass
class _FDRecord:
    candidate: int
    witness: int | None = None
    identity: tuple[int, int, int] | None = None
    state: str = 'PROVISIONAL'
    # Established by the private dup's acquisition, then screened before use.
    # A boolean/stat alone cannot prove same-inode witness custody; continuous
    # private custody is an explicit cooperative caller precondition.
    witness_custody: bool = False


class _FDs:
    """Acquisition provenance plus a private OFD witness, never inode-only.

    Witnesses never escape to traversal or I/O seams. A lost witness makes both
    slots unknown: no repair through the candidate and no speculative close.
    Two slots replaced by the same foreign OFD are outside the custody contract.
    """

    def __init__(self) -> None:
        self.held: dict[int, _FDRecord] = {}
        self._slots: dict[int, _FDRecord] = {}
        self._dup_command = getattr(fcntl, 'F_DUPFD_CLOEXEC', None)
        _require(self._dup_command is not None and hasattr(fcntl, 'F_GETFL')
                 and hasattr(fcntl, 'F_SETFL') and hasattr(os, 'O_CLOEXEC'))

    def _lost_witness(self, record: _FDRecord) -> None:
        record.witness_custody = False
        record.state = 'UNKNOWN'

    def _witness_info(self, record: _FDRecord) -> os.stat_result:
        _require(record.witness_custody and record.witness is not None)
        try:
            info = os.fstat(record.witness)
            if record.identity is None:
                # Only the still-stable acquisition/first-fstat cleanup can
                # establish an initial identity from this private dup.
                _require(record.state == 'PROVISIONAL')
                record.identity = _identity(info)
            _require(_identity(info) == record.identity)
            return info
        except BaseException:
            self._lost_witness(record)
            raise

    def _challenge(self, record: _FDRecord) -> None:
        """Candidate only GETFL; alter/restore solely the still-owned witness."""
        self._witness_info(record)
        witness = record.witness
        saved = fcntl.fcntl(witness, fcntl.F_GETFL)
        try:
            for enabled in (False, True):
                desired = saved | os.O_NONBLOCK if enabled else saved & ~os.O_NONBLOCK
                self._witness_info(record)
                fcntl.fcntl(witness, fcntl.F_SETFL, desired)
                observed_w = fcntl.fcntl(witness, fcntl.F_GETFL)
                _require(observed_w == desired)
                try:
                    observed_c = fcntl.fcntl(record.candidate, fcntl.F_GETFL)
                except Exception:
                    record.state = 'UNKNOWN'
                    raise
                if observed_c != observed_w:
                    record.state = 'FOREIGN'
                    _require(False)
        finally:
            # If the witness disappeared/changed, this screen poisons custody
            # BEFORE SETFL. Never use the candidate to restore flags instead.
            self._witness_info(record)
            fcntl.fcntl(witness, fcntl.F_SETFL, saved)
            _require(fcntl.fcntl(witness, fcntl.F_GETFL) == saved)

    def _prove(self, record: _FDRecord) -> None:
        self._witness_info(record)
        try:
            _require(_identity(os.fstat(record.candidate)) == record.identity)
        except Exception:
            record.state = 'UNKNOWN'
            raise
        # The challenge is the last proof, after the fstat seam, not a stat-only
        # confirmation after which a foreign same-inode slot can be adopted.
        self._challenge(record)

    def require_owned(self, fd: int) -> None:
        record = self.held.get(fd)
        _require(record is not None and record.state == 'HELD')
        try:
            with _stable():
                self._prove(record)
        except Exception:
            if record.state == 'HELD':
                record.state = 'UNKNOWN'
            raise RuntimeError(_ERROR) from None

    def _collision(self, fd: int) -> bool:
        prior = self._slots.get(fd)
        if prior is None:
            return False
        if prior.witness == fd:
            self._lost_witness(prior)
        else:
            prior.state = 'FOREIGN'
        return True

    def open(self, path: str, flags: int, mode: int = 0o777, *,
             dir_fd: int | None = None) -> tuple[int, os.stat_result]:
        if dir_fd is not None:
            self.require_owned(dir_fd)
        with _stable():
            # The caller guarantees trusted acquisition -> registration -> dup
            # is stable. No take(os.open(...)) or arbitrary supplied-fd adoption.
            fd = os.open(path, flags | os.O_CLOEXEC, mode, dir_fd=dir_fd)
            if self._collision(fd):
                # This NEW acquisition is ours in this stable window; the old
                # record is invalidated, not used to bless the reused slot.
                os.close(fd)
                _require(False)
            record = _FDRecord(fd)
            self.held[fd] = record
            self._slots[fd] = record
            try:
                witness = fcntl.fcntl(fd, self._dup_command, 0)
                if self._collision(witness):
                    os.close(witness)  # fresh private-dup acquisition only
                    _require(False)
                record.witness = witness
                record.witness_custody = True
                self._slots[witness] = record
                info = os.fstat(fd)  # first fstat AFTER provisional + private dup
                record.identity = _identity(info)
                _require(not os.get_inheritable(witness))
                self._challenge(record)
                record.state = 'HELD'
                if dir_fd is not None:
                    self.require_owned(dir_fd)
                return fd, info
            except BaseException:
                # First fstat EIO is not a registry hole. Capability failure may
                # also close a still-stable fresh acquisition by provenance, not
                # by an inode fallback; lost custody/foreign never gets that exit.
                self._release(record, bootstrap=True)
                raise

    def _forget(self, record: _FDRecord) -> None:
        for slot in (record.candidate, record.witness):
            if slot is not None and self._slots.get(slot) is record:
                self._slots.pop(slot)
        if self.held.get(record.candidate) is record:
            self.held.pop(record.candidate)
        record.witness = None
        record.identity = None
        record.witness_custody = False
        record.state = 'CLOSED'

    def _release(self, record: _FDRecord, *, bootstrap: bool = False) -> bool:
        valid = True
        interrupted: BaseException | None = None
        try:
            with _stable():
                candidate_owned = False
                try:
                    if bootstrap and record.state == 'PROVISIONAL':
                        if record.witness is not None:
                            try:
                                self._challenge(record)
                                candidate_owned = True
                            except Exception:
                                valid = False
                                # Only continuous fresh acquisition is an
                                # alternative cleanup proof on capability loss.
                                if (record.state == 'PROVISIONAL'
                                        and record.witness_custody):
                                    self._witness_info(record)
                                    candidate_owned = True
                        else:
                            # Dup allocation failed before a witness existed.
                            candidate_owned = True
                    elif record.state == 'HELD':
                        self._prove(record)
                        candidate_owned = True
                    else:
                        valid = False
                    if candidate_owned:
                        os.close(record.candidate)
                except Exception:
                    valid = False
                except BaseException as error:
                    interrupted = error
                    valid = False
                finally:
                    try:
                        if record.witness_custody:
                            self._witness_info(record)
                            witness = record.witness
                            record.witness_custody = False
                            os.close(witness)
                        elif record.witness is not None:
                            valid = False
                    except Exception:
                        valid = False
                    except BaseException as error:
                        interrupted = interrupted or error
                        valid = False
        finally:
            # Even unknown/open slots are no longer retained by a dispatcher or
            # registry. They can remain until process exit, not be blind-closed.
            self._forget(record)
        if interrupted is not None:
            raise interrupted
        return valid

    def close(self, fd: int) -> bool:
        record = self.held.get(fd)
        return False if record is None else self._release(record)

    def finish(self, fd: int) -> None:
        # Finally blocks must release owned resources without converting an
        # owner interrupt/SystemExit into an ordinary fixed-error exception.
        unwinding = sys.exception()
        try:
            closed = self.close(fd)
        except Exception:
            closed = False
        if unwinding is None or isinstance(unwinding, Exception):
            _require(closed)

    def close_all(self) -> bool:
        valid = True
        interrupted: BaseException | None = None
        for fd in reversed(tuple(self.held)):
            try:
                valid = self.close(fd) and valid
            except BaseException as error:
                interrupted = interrupted or error
                valid = False
        if interrupted is not None:
            raise interrupted
        return valid

    def recheck(self, fd: int) -> None:
        # Still check/poison on an interrupt, but an ordinary proof failure must
        # not replace the caller's already-unwinding BaseException.
        unwinding = sys.exception()
        try:
            self.require_owned(fd)
        except Exception:
            if unwinding is None or isinstance(unwinding, Exception):
                raise

    @contextmanager
    def using(self, fd: int) -> Iterator[None]:
        self.require_owned(fd)
        try:
            yield
        finally:
            self.recheck(fd)

    def fstat(self, fd: int) -> os.stat_result:
        with self.using(fd):
            return os.fstat(fd)

    def name_info(self, parent_fd: int, name: str) -> os.stat_result:
        with self.using(parent_fd):
            return _name_info(parent_fd, name)

    def read(self, fd: int, amount: int) -> bytes:
        with self.using(fd):
            return os.read(fd, amount)

    def write(self, fd: int, data: memoryview) -> int:
        with self.using(fd):
            return os.write(fd, data)

    def pread(self, fd: int, amount: int, offset: int) -> bytes:
        with self.using(fd):
            return os.pread(fd, amount, offset)

    def chmod(self, fd: int, mode: int) -> None:
        with self.using(fd):
            os.fchmod(fd, mode)

    def sync(self, fd: int) -> None:
        with self.using(fd):
            os.fsync(fd)

    def readlink(self, parent_fd: int, name: str) -> str:
        with self.using(parent_fd):
            return os.readlink(name, dir_fd=parent_fd)


@dataclass
class _CreationTicket:
    owner_thread: int
    parent_fd: int
    name: str
    consumed: bool = False
    poisoned: bool = False

    def check(self) -> None:
        _require(self.consumed and not self.poisoned)


@dataclass
class _ScanTicket:
    owner_thread: int
    candidate: int
    pool: _FDs
    consumed: bool = False
    poisoned: bool = False

    def check(self) -> None:
        _require(self.consumed and not self.poisoned)


class _CopyAudit:
    """One lazy permanent dispatcher; only short operation tickets are active."""

    _HANDSHAKE = 'e2e_frontend_copy.private_dispatcher'
    _REMOVALS = frozenset({
        'os.rename', 'os.remove', 'os.rmdir', 'os.link', 'os.symlink',
        'os.chmod', 'os.chown', 'os.utime', 'os.truncate',
    })

    def __init__(self) -> None:
        self._attempted = False
        self._owner_thread: int | None = None
        self._nonce: object | None = None
        self._seen = False
        self._active: _CreationTicket | _ScanTicket | None = None

    def _deny(self, ticket: _CreationTicket | _ScanTicket) -> None:
        ticket.poisoned = True
        raise RuntimeError(_ERROR) from None

    def __call__(self, event: str, args: tuple) -> None:
        if self._active is None and self._nonce is None:
            return  # inactive FIRST; no retained copy/root/path/fd references
        if event == self._HANDSHAKE:
            if (self._nonce is not None and len(args) == 1 and args[0] is self._nonce
                    and threading.get_ident() == self._owner_thread):
                self._seen = True
            return
        ticket = self._active
        if isinstance(ticket, _CreationTicket):
            if event == 'os.mkdir':
                if (threading.get_ident() != ticket.owner_thread or ticket.consumed
                        or ticket.poisoned
                        or args != (ticket.name, 0o700, ticket.parent_fd)):
                    self._deny(ticket)
                ticket.consumed = True  # native event, not wrapper-wide permission
            elif event in self._REMOVALS:
                self._deny(ticket)
            elif event == 'open':
                if (len(args) != 3 or not isinstance(args[2], int)
                        or args[2] & (os.O_CREAT | os.O_TRUNC)
                        or args[2] & os.O_ACCMODE != os.O_RDONLY):
                    self._deny(ticket)
        elif isinstance(ticket, _ScanTicket) and event == 'os.scandir':
            if (threading.get_ident() != ticket.owner_thread or ticket.consumed
                    or ticket.poisoned or args != (ticket.candidate,)):
                self._deny(ticket)
            ticket.consumed = True
            try:
                ticket.pool.require_owned(ticket.candidate)
            except Exception:
                self._deny(ticket)
            except BaseException:
                ticket.poisoned = True
                raise
        # fcntl audit events from the challenge are unrelated: return, no reentry.

    def ensure_installed(self) -> None:
        _require(self._owner_thread == threading.get_ident() and self._active is None)
        self._nonce = object()
        self._seen = False
        try:
            if not self._attempted:
                self._attempted = True
                sys.addaudithook(self)
            # Existing hooks can silently suppress addaudithook. A fresh private
            # nonce must reach this dispatcher on EVERY copy before target writes.
            sys.audit(self._HANDSHAKE, self._nonce)
            _require(self._seen)
        finally:
            self._nonce = None
            self._seen = False

    @contextmanager
    def session(self) -> Iterator[None]:
        _require(self._owner_thread is None)
        self._owner_thread = threading.get_ident()
        try:
            self.ensure_installed()
            yield
        finally:
            self._active = None
            self._nonce = None
            self._seen = False
            self._owner_thread = None

    @contextmanager
    def _window(self, ticket: _CreationTicket | _ScanTicket):
        if self._active is not None:
            self._deny(self._active)
        _require(self._owner_thread == threading.get_ident())
        self._active = ticket
        try:
            yield ticket
            ticket.check()
        finally:
            self._active = None

    def creating(self, parent_fd: int, name: str):
        _require(isinstance(name, str) and name not in ('', '.', '..') and '/' not in name)
        return self._window(_CreationTicket(threading.get_ident(), parent_fd, name))

    def scanning(self, pool: _FDs, fd: int):
        return self._window(_ScanTicket(threading.get_ident(), fd, pool))


# Only a definition at cold import. Instantiation/registration stays inside the
# public fixed-error projection; repeated copies reuse this inactive dispatcher.
_AUDIT: _CopyAudit | None = None


@dataclass(frozen=True)
class _Observation:
    info: os.stat_result
    link_text: str | None = None
    digest: bytes | None = None


class _Anchor:
    """Held absolute directory chain; system ancestors ignore time and UID."""

    def __init__(self, pool: _FDs, path: Path, *, strict_root: bool = False) -> None:
        _require(isinstance(path, Path) and path.is_absolute()
                 and '..' not in path.parts and len(path.parts) > 1)
        self.pool = pool
        self.strict_root = strict_root
        root_fd, root_info = pool.open('/', _DIR_FLAGS)
        _require(stat.S_ISDIR(root_info.st_mode))
        self.chain: list[tuple[int, str | None, os.stat_result]] = [
            (root_fd, None, root_info),
        ]
        for index, name in enumerate(path.parts[1:], start=1):
            parent_fd = self.chain[-1][0]
            before = pool.name_info(parent_fd, name)
            _require(stat.S_ISDIR(before.st_mode))
            fd, info = pool.open(name, _DIR_FLAGS, dir_fd=parent_fd)
            after = pool.name_info(parent_fd, name)
            if strict_root and index == len(path.parts) - 1:
                _require(_same(before, info) and _same(after, info))
            else:
                _require(_identity(before) == _identity(info)
                         and _identity(after) == _identity(info))
            self.chain.append((fd, name, info))
        self.fd = self.chain[-1][0]
        # Preserve the first validated root fingerprint. In particular, opening
        # the destination must not reset the source root's time baseline.
        self.info = self.chain[-1][2]
        self.check()

    def check(self) -> None:
        for index, (fd, name, expected) in enumerate(self.chain):
            strict = self.strict_root and index == len(self.chain) - 1
            current_fd = self.pool.fstat(fd)
            _require(_same(current_fd, expected) if strict
                     else _identity(current_fd) == _identity(expected))
            if index:
                parent_fd = self.chain[index - 1][0]
                current = self.pool.name_info(parent_fd, name)
                _require(_same(current, expected) if strict
                         else _identity(current) == _identity(expected))


class _SourceDir:
    def __init__(self, copy: _Copy, fd: int, info: os.stat_result,
                 relative: tuple[str, ...], parent: _SourceDir | None = None,
                 name: str | None = None) -> None:
        _owned(info, stat.S_IFDIR)
        self.copy = copy
        self.fd = fd
        self.info = info
        self.relative = relative
        self.parent = parent
        self.name = name
        copy.observe(relative, info)

    def check(self) -> None:
        self.copy.source_anchor.check()
        current: _SourceDir | None = self
        while current is not None:
            _require(_same(self.copy.pool.fstat(current.fd), current.info))
            if current.parent is not None:
                _require(_same(self.copy.pool.name_info(current.parent.fd, current.name),
                               current.info))
            current = current.parent


class _TargetDir:
    def __init__(self, copy: _Copy, fd: int, info: os.stat_result,
                 relative: tuple[str, ...], parent: _TargetDir | None = None,
                 name: str | None = None) -> None:
        _owned(info, stat.S_IFDIR)
        _require(stat.S_IMODE(info.st_mode) == 0o700)
        self.copy = copy
        self.fd = fd
        self.info = info
        self.relative = relative
        self.parent = parent
        self.name = name
        copy.targets[relative] = _Observation(info)

    def check(self) -> None:
        self.copy.target_anchor.check()
        current: _TargetDir | None = self
        while current is not None:
            _require(_same(self.copy.pool.fstat(current.fd), current.info))
            if current.parent is not None:
                _require(_same(self.copy.pool.name_info(current.parent.fd, current.name),
                               current.info))
            current = current.parent

    def refresh_after_creation(self) -> None:
        # Creating our own entries changes this directory's times. Its identity
        # and namespace anchor must not change. The final manifest checks every
        # expected entry and rejects additions or changes to completed entries.
        self.copy.target_anchor.check()
        if self.parent is not None:
            self.parent.check()
        current = self.copy.pool.fstat(self.fd)
        _require(_identity(current) == _identity(self.info))
        _owned(current, stat.S_IFDIR)
        _require(stat.S_IMODE(current.st_mode) == 0o700)
        if self.parent is not None:
            _require(_same(self.copy.pool.name_info(self.parent.fd, self.name), current))
        self.info = current
        self.copy.targets[self.relative] = _Observation(current)


class _Copy:
    def __init__(self, audit: _CopyAudit) -> None:
        self.audit = audit
        self.pool = _FDs()
        self.entries = 0
        self.file_bytes = 0
        self.scanned_entries = 0
        self.sources: dict[tuple[str, ...], _Observation] = {}
        self.targets: dict[tuple[str, ...], _Observation] = {}
        self.source_anchor: _Anchor
        self.target_anchor: _Anchor

    def observe(self, relative: tuple[str, ...], info: os.stat_result,
                link_text: str | None = None) -> None:
        value = _Observation(info, link_text)
        prior = self.sources.get(relative)
        if prior is not None:
            _require(_same(prior.info, info) and prior.link_text == link_text)
        self.sources[relative] = value

    def entry(self, depth: int, size: int | None = None) -> None:
        _require(depth <= MAX_DEPTH and self.entries < MAX_ENTRIES)
        if size is not None:
            _require(0 <= size <= MAX_FILE_BYTES
                     and self.file_bytes + size <= MAX_TOTAL_BYTES)
            self.file_bytes += size
        self.entries += 1

    @contextmanager
    def scan(self, fd: int) -> Iterator[Iterator[os.DirEntry[str]]]:
        """One native-before scan ticket, including the target-root empty check.

        A wrapper may replace the candidate before the real scandir event or
        after native return. Prove at the event and again BEFORE first iteration.
        The pending window ends before iteration; this is not a raw-close lock.
        """
        self.pool.require_owned(fd)
        iterator = None
        try:
            with self.audit.scanning(self.pool, fd) as ticket:
                iterator = os.scandir(fd)
                ticket.check()
                self.pool.require_owned(fd)
                ticket.check()
            yield iterator
        finally:
            try:
                if iterator is not None:
                    iterator.close()
            finally:
                self.pool.recheck(fd)

    def names(self, fd: int) -> list[str]:
        names: list[str] = []
        with self.scan(fd) as iterator:
            for entry in iterator:
                _require(self.scanned_entries < MAX_SCANNED_ENTRIES)
                self.scanned_entries += 1
                names.append(entry.name)
        return sorted(names)

    def source_directory(self, parent: _SourceDir, name: str,
                         before: os.stat_result) -> _SourceDir:
        parent.check()
        _owned(before, stat.S_IFDIR)
        fd, info = self.pool.open(name, _DIR_FLAGS, dir_fd=parent.fd)
        _require(_same(before, info) and _same(self.pool.name_info(parent.fd, name), info))
        parent.check()
        return _SourceDir(self, fd, info, parent.relative + (name,), parent, name)

    def target_directory(self, parent: _TargetDir, name: str,
                         depth: int) -> _TargetDir:
        self.entry(depth)
        parent.check()
        with self.audit.creating(parent.fd, name) as ticket:
            # A single real mkdir event is the creation provenance. Only that
            # event is allowed: returning wrappers cannot rename or create again.
            with self.pool.using(parent.fd):
                os.mkdir(name, mode=0o700, dir_fd=parent.fd)
            ticket.check()
            before = self.pool.name_info(parent.fd, name)
            _owned(before, stat.S_IFDIR)
            fd, info = self.pool.open(name, _DIR_FLAGS, dir_fd=parent.fd)
            _require(_same(before, info) and stat.S_IMODE(info.st_mode) == 0o700
                     and _same(self.pool.name_info(parent.fd, name), info))
            # Keep the namespace fence through first binding AND the legal
            # parent-times refresh; never absorb a substituted existing inode.
            parent.refresh_after_creation()
            parent.check()
            _require(_same(self.pool.fstat(fd), info)
                     and _same(self.pool.name_info(parent.fd, name), info))
            ticket.check()
        self.pool.chmod(fd, 0o700)
        self.pool.sync(fd)
        ready = self.pool.fstat(fd)
        _owned(ready, stat.S_IFDIR)
        _require(_identity(ready) == _identity(info)
                 and stat.S_IMODE(ready.st_mode) == 0o700
                 and _same(self.pool.name_info(parent.fd, name), ready))
        parent.check()
        return _TargetDir(self, fd, ready, parent.relative + (name,), parent, name)

    def file(self, source_parent: _SourceDir, source_name: str,
             before: os.stat_result, target: _TargetDir, name: str,
             depth: int) -> None:
        _owned(before, stat.S_IFREG)
        self.entry(depth, before.st_size)
        source_parent.check()
        read_fd, opened = self.pool.open(
            source_name, _READ_FLAGS, dir_fd=source_parent.fd,
        )
        try:
            _owned(opened, stat.S_IFREG)
            _require(_same(before, opened)
                     and _same(self.pool.name_info(source_parent.fd, source_name), opened))
            self.observe(source_parent.relative + (source_name,), opened)
            source_parent.check()
            target.check()
            write_fd, created = self.pool.open(
                name, _CREATE_FLAGS, 0o600, dir_fd=target.fd,
            )
            try:
                _owned(created, stat.S_IFREG)
                _require(created.st_nlink == 1 and created.st_size == 0
                         and _identity(created) != _identity(opened)
                         and _same(self.pool.name_info(target.fd, name), created))
                target.refresh_after_creation()
                target.check()
                _require(_same(self.pool.fstat(write_fd), created)
                         and _same(self.pool.name_info(target.fd, name), created))
                self.pool.chmod(write_fd, 0o600)
                ready = self.pool.fstat(write_fd)
                _owned(ready, stat.S_IFREG)
                _require(_identity(ready) == _identity(created)
                         and ready.st_nlink == 1 and ready.st_size == 0
                         and stat.S_IMODE(ready.st_mode) == 0o600
                         and _same(self.pool.name_info(target.fd, name), ready))
                created = ready
                remaining = opened.st_size
                written = 0
                digest = hashlib.sha256()
                expected_write = created
                while remaining:
                    source_parent.check()
                    target.check()
                    _require(_same(self.pool.fstat(read_fd), opened)
                             and _same(self.pool.name_info(source_parent.fd, source_name),
                                       opened))
                    block = self.pool.read(read_fd, min(READ_CHUNK_BYTES, remaining))
                    _require(0 < len(block) <= remaining)
                    _require(_same(self.pool.fstat(read_fd), opened))
                    digest.update(block)
                    view = memoryview(block)
                    while view:
                        target.check()
                        current = self.pool.fstat(write_fd)
                        _require(_same(current, expected_write)
                                 and _same(self.pool.name_info(target.fd, name), current))
                        amount = self.pool.write(write_fd, view)
                        _require(0 < amount <= len(view))
                        written += amount
                        expected_write = self.pool.fstat(write_fd)
                        _owned(expected_write, stat.S_IFREG)
                        _require(_identity(expected_write) == _identity(created)
                                 and expected_write.st_size == written
                                 and expected_write.st_nlink == 1
                                 and stat.S_IMODE(expected_write.st_mode) == 0o600
                                 and _same(self.pool.name_info(target.fd, name), expected_write))
                        view = view[amount:]
                    remaining -= len(block)
                _require(self.pool.read(read_fd, 1) == b'')
                _require(_same(self.pool.fstat(read_fd), opened)
                         and _same(self.pool.name_info(source_parent.fd, source_name), opened))
                source_parent.check()
                target.check()
                _require(_same(self.pool.fstat(write_fd), expected_write))
                self.pool.sync(write_fd)
                _require(_same(self.pool.fstat(write_fd), expected_write))
                mode = 0o700 if opened.st_mode & stat.S_IXUSR else 0o600
                self.pool.chmod(write_fd, mode)
                self.pool.sync(write_fd)
                final = self.pool.fstat(write_fd)
                _owned(final, stat.S_IFREG)
                _require(_identity(final) == _identity(created)
                         and final.st_nlink == 1 and final.st_size == opened.st_size
                         and stat.S_IMODE(final.st_mode) == mode
                         and _same(self.pool.name_info(target.fd, name), final))
                expected_digest = digest.digest()
                _require(self.file_digest(write_fd, final) == expected_digest)
                _require(_same(self.pool.name_info(target.fd, name), final))
                self.targets[target.relative + (name,)] = _Observation(
                    final, digest=expected_digest,
                )
                target.check()
            finally:
                self.pool.finish(write_fd)
        finally:
            self.pool.finish(read_fd)

    def file_digest(self, fd: int, expected: os.stat_result) -> bytes:
        _require(_same(self.pool.fstat(fd), expected))
        digest = hashlib.sha256()
        offset = 0
        while offset < expected.st_size:
            _require(_same(self.pool.fstat(fd), expected))
            block = self.pool.pread(fd, min(READ_CHUNK_BYTES, expected.st_size - offset), offset)
            _require(0 < len(block) <= expected.st_size - offset)
            digest.update(block)
            offset += len(block)
        _require(self.pool.pread(fd, 1, offset) == b''
                 and _same(self.pool.fstat(fd), expected))
        return digest.digest()

    def read_link(self, parent: _SourceDir, name: str,
                  before: os.stat_result) -> str:
        parent.check()
        _owned(before, stat.S_IFLNK)
        _require(_same(self.pool.name_info(parent.fd, name), before))
        text = self.pool.readlink(parent.fd, name)
        _require(0 < len(os.fsencode(text)) <= MAX_LINK_TEXT_BYTES
                 and not text.startswith('/'))
        _require(_same(self.pool.name_info(parent.fd, name), before))
        parent.check()
        self.observe(parent.relative + (name,), before, text)
        return text

    @contextmanager
    def resolve_link(self, root: _SourceDir, parent: _SourceDir, name: str,
                     before: os.stat_result):
        """Yield a real root-contained directory or (parent, name, file stat).

        Temporary descriptors remain held for the consumer. Every intermediate
        symlink is observed; repeated links exhaust a per-resolution step bound.
        Directory-copy cycles are checked separately against the ancestor chain.
        """
        opened: list[int] = []
        try:
            lineage = [parent]
            while lineage[-1] is not root:
                _require(lineage[-1].parent is not None)
                lineage.append(lineage[-1].parent)
            lineage.reverse()
            pending = deque(self.read_link(parent, name, before).split('/'))
            steps = 0
            while pending:
                _require(steps < MAX_LINK_STEPS and len(pending) <= MAX_LINK_STEPS)
                steps += 1
                component = pending.popleft()
                current = lineage[-1]
                current.check()
                if component in ('', '.'):
                    continue
                if component == '..':
                    _require(len(lineage) > 1)
                    lineage.pop()
                    continue
                relative = current.relative + (component,)
                # Do not reach an excluded browser binary through an alias.
                _require(relative[:len(_BROWSER_CACHE)] != _BROWSER_CACHE)
                info = self.pool.name_info(current.fd, component)
                if stat.S_ISLNK(info.st_mode):
                    text = self.read_link(current, component, info)
                    pending.extendleft(reversed(text.split('/')))
                elif stat.S_ISDIR(info.st_mode):
                    _require(len(lineage) <= MAX_DEPTH)
                    child = self.source_directory(current, component, info)
                    opened.append(child.fd)
                    lineage.append(child)
                else:
                    _owned(info, stat.S_IFREG)
                    _require(not pending)
                    yield (current, component, info)
                    return
            yield lineage[-1]
        finally:
            for fd in reversed(opened):
                self.pool.finish(fd)

    def directory(self, source: _SourceDir, target: _TargetDir,
                  depth: int, ancestors: frozenset[tuple[int, int, int]],
                  dependency_root: _SourceDir | None = None) -> None:
        source.check()
        target.check()
        names = self.names(source.fd)
        source.check()
        if not source.relative:
            _require('node_modules' in names)
        for name in names:
            if dependency_root is None:
                if name.startswith('.env'):
                    continue
                if not source.relative and name in _SOURCE_EXCLUDED and name != 'node_modules':
                    continue
            elif target.relative + (name,) == _BROWSER_CACHE:
                # A directory alias can change the canonical source namespace.
                # The fixed exclusion is the materialized destination subtree;
                # another ordinary cache-store/ms-playwright remains copyable.
                continue
            source.check()
            target.check()
            info = self.pool.name_info(source.fd, name)
            if stat.S_ISLNK(info.st_mode):
                _require(dependency_root is not None)
                with self.resolve_link(dependency_root, source, name, info) as resolved:
                    if isinstance(resolved, _SourceDir):
                        identity = _identity(resolved.info)
                        _require(identity not in ancestors)
                        child_target = self.target_directory(target, name, depth + 1)
                        try:
                            self.directory(resolved, child_target, depth + 1,
                                           ancestors | {identity}, dependency_root)
                        finally:
                            self.pool.finish(child_target.fd)
                    else:
                        parent, source_name, actual = resolved
                        self.file(parent, source_name, actual, target, name, depth + 1)
            elif stat.S_ISDIR(info.st_mode):
                identity = _identity(info)
                _require(identity not in ancestors)
                child_source = self.source_directory(source, name, info)
                try:
                    child_target = self.target_directory(target, name, depth + 1)
                    try:
                        child_root = dependency_root
                        if not source.relative and name == 'node_modules':
                            child_root = child_source
                        self.directory(child_source, child_target, depth + 1,
                                       ancestors | {identity}, child_root)
                    finally:
                        self.pool.finish(child_target.fd)
                finally:
                    self.pool.finish(child_source.fd)
            else:
                _require(not (not source.relative and name == 'node_modules'))
                self.file(source, name, info, target, name, depth + 1)
        source.check()
        target.check()
        self.pool.sync(target.fd)

    def verify_manifest(self, anchor: _Anchor,
                        entries: dict[tuple[str, ...], _Observation], *,
                        destination: bool) -> None:
        children: dict[tuple[str, ...], list[tuple[str, _Observation]]] = {}
        for relative, value in entries.items():
            if relative:
                children.setdefault(relative[:-1], []).append((relative[-1], value))

        def visit(fd: int, relative: tuple[str, ...], observation: _Observation) -> None:
            anchor.check()
            _require(_same(self.pool.fstat(fd), observation.info))
            expected = children.get(relative, [])
            if destination:
                # Final enumeration shares the same bounded scan budget as the
                # copy, including deliberate exclusions and expanded aliases.
                _require(set(self.names(fd)) == {name for name, _ in expected})
            for name, value in expected:
                anchor.check()
                _require(_same(self.pool.name_info(fd, name), value.info))
                if value.link_text is not None:
                    _require(not destination
                             and self.pool.readlink(fd, name) == value.link_text
                             and _same(self.pool.name_info(fd, name), value.info))
                    continue
                flags = _DIR_FLAGS if stat.S_ISDIR(value.info.st_mode) else _READ_FLAGS
                child_fd, info = self.pool.open(name, flags, dir_fd=fd)
                try:
                    _require(_same(info, value.info))
                    if stat.S_ISDIR(info.st_mode):
                        visit(child_fd, relative + (name,), value)
                    else:
                        _owned(info, stat.S_IFREG)
                        if destination:
                            _require(info.st_nlink == 1
                                     and stat.S_IMODE(info.st_mode) in (0o600, 0o700)
                                     and value.digest is not None)
                            _require(self.file_digest(child_fd, info) == value.digest)
                    _require(_same(self.pool.fstat(child_fd), value.info)
                             and _same(self.pool.name_info(fd, name), value.info))
                finally:
                    self.pool.finish(child_fd)
            _require(_same(self.pool.fstat(fd), observation.info))
            anchor.check()

        visit(anchor.fd, (), entries[()])

    def run(self, source: Path, destination: Path) -> None:
        _require(isinstance(source, Path) and isinstance(destination, Path)
                 and source.is_absolute() and destination.is_absolute())
        _require(source != destination and source not in destination.parents
                 and destination not in source.parents)
        self.source_anchor = _Anchor(self.pool, source, strict_root=True)
        self.target_anchor = _Anchor(self.pool, destination)
        self.source_anchor.check()
        source_info = self.source_anchor.info
        target_info = self.pool.fstat(self.target_anchor.fd)
        _require(_identity(source_info) != _identity(target_info))
        source_dir = _SourceDir(self, self.source_anchor.fd, source_info, ())
        target_dir = _TargetDir(self, self.target_anchor.fd, target_info, ())
        with self.scan(target_dir.fd) as iterator:
            _require(next(iterator, None) is None)
        self.entry(0)
        self.directory(source_dir, target_dir, 0, frozenset({_identity(source_info)}))
        self.verify_manifest(self.source_anchor, self.sources, destination=False)
        self.verify_manifest(self.target_anchor, self.targets, destination=True)
        source_dir.check()
        target_dir.check()


def copy_frontend(*, source: Path, destination: Path) -> None:
    """Copy fixed caller-supplied roots; the controller supplies its own paths.

    Limits are module constants, not argv/environment knobs. Ordinary failures
    have the same public error; owner interrupts remain BaseException. Partial
    bytes remain: only known-owned descriptors and transient state are released.
    """
    global _AUDIT
    copy: _Copy | None = None
    failed = False
    closed = True
    try:
        # All lazy construction, nonce registration and copy work is inside the
        # public fixed-error projection. Cold import merely defines _AUDIT=None.
        if _AUDIT is None:
            _AUDIT = _CopyAudit()
        with _AUDIT.session():
            copy = _Copy(_AUDIT)
            copy.run(source, destination)
    except Exception:
        failed = True
    finally:
        if copy is not None:
            try:
                closed = copy.pool.close_all()
            except Exception:
                closed = False
    if failed or not closed:
        raise RuntimeError(_ERROR) from None
    return None
