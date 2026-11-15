"""Process-local owned-storage guard; no application imports or ambient authority.

Multiply-linked files are limited to real API publication and an explicitly
installed, single-pair artifact producer. A pre-syscall audit event is not proof
that a link succeeded: both names are checked against held descriptors, and
artifact writers are made OS-readonly before publication. This is a
cooperative guard for trusted Python, not an OS sandbox against native code or
other processes racing inside an individual filesystem syscall.
"""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
import errno
import fcntl
import os
from pathlib import Path
import re
import stat
import sys
import threading


_COMPONENT_ERROR = 'E2E_CONTROL: storage target has unowned symlink/hardlink components'
_OUTSIDE_ERROR = 'E2E_CONTROL: storage mutation is outside owned storage/tmp'
_UUID4_STAGING = re.compile(
    r'\.([0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})\.staging'
)
_ARTIFACT_STAGING = re.compile(
    r'\.([0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})'
    r'(\.md|\.json|\.pdf|\.png)\.staging'
)
_ARTIFACT_SUFFIXES = {'mineru': frozenset(('.md', '.json')),
                      'binary': frozenset(('.pdf', '.png', '.json'))}
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
_UPLOAD_CREATE_FLAGS = (os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                        | getattr(os, 'O_CLOEXEC', 0))
_DIRECTORY_FLAGS = (os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK
                    | getattr(os, 'O_CLOEXEC', 0))
_INSTALLED = None


def _deny() -> None:
    raise RuntimeError(_COMPONENT_ERROR) from None


def _scope(grant: dict) -> dict:
    # These two envelope fields legitimately advance after the role claim.
    return deepcopy({key: value for key, value in grant.items()
                     if key not in ('authorized_action', 'lifecycle_phase')})


def _directory_identity(info: os.stat_result) -> tuple:
    return info.st_dev, info.st_ino, info.st_uid, info.st_mode


def _file_identity(info: os.stat_result) -> tuple:
    # Link/unlink changes ctime/nlink; neither is an immutable-byte identity.
    # nlink and permissions are checked separately at every transition.
    return (info.st_dev, info.st_ino, info.st_uid, info.st_mode,
            info.st_size, info.st_mtime_ns)


@dataclass
class _Publication:
    source: str
    destination: str
    directory: tuple
    storage: tuple
    file: tuple | None
    state: str = 'staged'
    destination_blocked: bool = False
    artifact: str | None = None
    frozen: bool = False


@dataclass
class _ArtifactCall:
    producer: str
    suffix: str
    publication: _Publication | None = None
    used: bool = False
    cleanup: bool = False


@dataclass
class _FrozenFD:
    publication: _Publication
    file: tuple


@dataclass
class _Syscall:
    event: str
    args: tuple
    publication: _Publication
    directory_fd: int
    used: bool = False


@dataclass
class _WriteOpen:
    name: str
    flags: int
    directory_fd: int
    directory: tuple
    storage: tuple
    used: bool = False
    artifact: _ArtifactCall | None = None


@dataclass
class _UploadWriter:
    name: str
    directory_fd: int
    directory: tuple
    storage: tuple
    file: tuple
    publication: _Publication | None
    invalid: bool = False
    access: int = os.O_WRONLY


class _OwnedFD(int):
    """An OS descriptor number; only the issuing guard owns its object identity."""
    __slots__ = ()


@dataclass
class _FDLease:
    token: _OwnedFD
    identity: tuple
    writer: _UploadWriter | None = None
    frozen: _FrozenFD | None = None


class _StorageGuard:
    def __init__(self, grant: dict, require_context, current_purpose):
        self._scope = _scope(grant)
        self._require_context = require_context
        self._current_purpose = current_purpose
        self._storage = Path(grant['storage'])
        self._roots = (self._storage, Path(grant['root']) / 'tmp')
        if any(not root.is_absolute() or str(root) != os.path.abspath(root)
               for root in self._roots):
            _deny()
        self._uploads = self._storage / 'uploads'
        self._lock = threading.RLock()
        self._local = threading.local()
        self._publications: dict[Path, _Publication] = {}
        self._names: dict[tuple, _Publication] = {}
        self._consumed: set[str] = set()
        self._writers: dict[int, _UploadWriter] = {}
        self._frozen_fds: dict[int, _FrozenFD] = {}
        self._fd_leases: dict[int, _FDLease] = {}
        # Numeric evidence, not OS ownership. One entry per reused/retired slot;
        # no per-generation history or sentinel descriptor is retained.
        self._raw_fd_denied: set[int] = set()
        self._artifact_live = None
        self._open = os.open
        self._link = os.link
        self._unlink = os.unlink
        self._remove = os.remove
        self._dup = os.dup
        self._dup2 = os.dup2
        self._close = os.close
        self._write = os.write

    def _retire_fd(self, number: int, identity: tuple, lease: _FDLease | None) -> None:
        """Retire this generation, never whichever lease now occupies its number."""
        self._raw_fd_denied.add(number)
        if self._fd_leases.get(number) is not lease:
            return
        if lease is not None:
            if lease.identity[:2] != identity[:2]:
                _deny()
            self._fd_leases.pop(number)
        frozen = self._frozen_fds.get(number)
        if frozen is not None and frozen.file[:2] == identity[:2]:
            self._frozen_fds.pop(number)

    def _abandon_lease(self, number: int, lease: _FDLease) -> None:
        """Release only an obsolete lease's own writer metadata and held DIRFD."""
        if self._fd_leases.get(number) is not lease:
            return
        self._retire_fd(number, lease.identity, lease)
        writer = lease.writer
        if writer is not None and self._writers.get(number) is writer:
            self._writers.pop(number)
            self._invalidate_writer(writer)
            if not any(value is writer for value in self._writers.values()):
                self._close_directory_fd(writer.directory_fd, writer.directory)

    def _fd_number(self, value) -> int:
        """Public FD admission precedes every lookup or mutation of a writer."""
        if type(value) is _OwnedFD:
            number = int(value)
            lease = self._fd_leases.get(number)
            # Numeric equality or constructing an int subclass is not a lease.
            if lease is None or lease.token is not value:
                _deny()
        elif type(value) is int:
            number = value
            if number in self._raw_fd_denied:
                _deny()
            lease = self._fd_leases.get(number)
        else:
            _deny()
        if lease is not None and not self._inode_fd(number, lease.identity):
            # No current successor has been issued. Retire this old owner only;
            # never close the foreign inode that native code put into its slot.
            self._abandon_lease(number, lease)
            _deny()
        frozen = self._frozen_fds.get(number)
        if frozen is not None and not self._inode_fd(number, frozen.file):
            self._retire_fd(number, frozen.file, lease)
            _deny()
        return number

    def _public_directory_fd(self, value):
        return None if value is None else self._fd_number(value)

    def _evidence_fd(self, value) -> int:
        # Internal raw descriptors/audit dir_fd values have separate expected
        # directory/file evidence. They do not acquire a current writer lease.
        if type(value) is _OwnedFD:
            return self._fd_number(value)
        if type(value) is not int:
            _deny()
        return value

    def _created_fd(self, number: int) -> os.stat_result:
        """A successful native allocation replaces the old slot, not its evidence."""
        if type(number) is not int:
            _deny()
        info = os.fstat(number)
        previous = self._fd_leases.get(number)
        if previous is not None:
            self._abandon_lease(number, previous)
        # A saved-native duplicate may have no lease. Its old numeric deny
        # evidence survives a new open and every later successful close.
        if self._frozen_fds.pop(number, None) is not None:
            self._raw_fd_denied.add(number)
        return info

    def _issue_fd(self, number: int, identity: tuple, *, writer=None) -> _OwnedFD:
        """Issue one object identity after a real open/dup, with the same OS number."""
        info = self._created_fd(number)
        if (info.st_dev, info.st_ino) != identity[:2]:
            _deny()
        token = _OwnedFD(number)
        self._fd_leases[number] = _FDLease(token, identity, writer=writer)
        if writer is not None:
            self._writers[number] = writer
        return token

    def _allocate_internal_fd(self, number: int) -> int:
        # Capture the actual allocation before retiring old slot metadata. If
        # that fails, the caller has not received this temporary descriptor yet.
        info = os.fstat(number)
        identity = info.st_dev, info.st_ino
        try:
            self._created_fd(number)
        except BaseException:
            self._close_file_fd(number, identity)
            raise
        return number

    def _remember_frozen_fd(self, number: int, frozen: _FrozenFD) -> None:
        lease = self._fd_leases.get(number)
        if lease is not None:
            if lease.identity[:2] != frozen.file[:2]:
                _deny()
            lease.frozen = frozen
        self._frozen_fds[number] = frozen

    def _live(self, *, publication: bool = False) -> dict:
        grant = self._require_context()
        if _scope(grant) != self._scope:
            _deny()
        if publication and (self._current_purpose() != 'api'
                            or grant.get('purpose') != 'api'
                            or grant.get('fake_cases') not in ('import_pipeline', 'import_worker_takeover')
                            or grant.get('metadata') is not False):
            _deny()
        return grant

    def _install_artifact_authority(self, live) -> None:
        """Private install seam; a live check is not a mutation capability."""
        with self._lock:
            if self._artifact_live is not None:
                _deny()
            self._live()
            live()
            self._artifact_live = live

    def _artifact_authority(self) -> None:
        self._live()
        if self._artifact_live is None:
            _deny()
        self._artifact_live()

    def _record_live(self, record: _Publication) -> None:
        if record.artifact is None:
            self._live(publication=True)
        else:
            self._artifact_authority()

    def _artifact_ticket(self, record: _Publication | None = None) -> _ArtifactCall:
        self._artifact_authority()
        call = getattr(self._local, 'artifact', None)
        if (call is None or call.producer not in _ARTIFACT_SUFFIXES
                or call.suffix not in _ARTIFACT_SUFFIXES[call.producer]
                or (record is not None and (call.publication is not record
                                           or call.producer != record.artifact))):
            _deny()
        return call

    @contextmanager
    def _artifact_producer(self, producer: str, suffix: str):
        with self._lock:
            self._artifact_authority()
            if (producer not in _ARTIFACT_SUFFIXES or type(suffix) is not str
                    or suffix not in _ARTIFACT_SUFFIXES[producer]
                    or getattr(self._local, 'artifact', None) is not None):
                _deny()
            call = _ArtifactCall(producer, suffix)
            self._local.artifact = call
        try:
            yield call
        finally:
            with self._lock:
                self._local.artifact = None

    @contextmanager
    def _artifact_cleanup(self, source: str, destination: str):
        with self._lock:
            self._artifact_authority()
            if type(source) is not str or type(destination) is not str:
                _deny()
            match = _ARTIFACT_STAGING.fullmatch(source)
            if match is None or destination != match[1] + match[2]:
                _deny()
            record = self._publications.get(self._uploads / source)
            if (record is None or record.artifact is None or record.source != source
                    or record.destination != destination
                    or self._publications.get(self._uploads / destination) is not record
                    or record.state not in ('staged', 'pending', 'published',
                                            'staging_removed', 'removed')):
                _deny()
            previous = getattr(self._local, 'artifact', None)
            if previous is not None and previous.publication is not record:
                _deny()
            call = _ArtifactCall(record.artifact, match[2], record, used=True, cleanup=True)
            self._local.artifact = call
        try:
            # Check the entire pair before even a single-final cleanup. A known
            # name never licenses deletion of an existing/foreign destination.
            with self._lock:
                held = None
                held_identity = None
                try:
                    if record.destination_blocked:
                        _deny()
                    self._checked(self._uploads)
                    try:
                        storage = self._storage.lstat()
                    except FileNotFoundError:
                        if record.state != 'removed':
                            _deny()
                    else:
                        if _directory_identity(storage) != record.storage:
                            _deny()
                    if record.state == 'removed' and not self._uploads.exists():
                        for name in (source, destination):
                            if (self._uploads / name).exists():
                                _deny()
                    else:
                        held = self._allocate_internal_fd(self._open(self._uploads, _DIRECTORY_FLAGS))
                        held_identity = _directory_identity(os.fstat(held))
                        self._directory(held, record)
                        if record.state == 'published':
                            self._verify_final(record, held)
                        elif record.state == 'pending':
                            self._verify_pair(record, held)
                        elif record.state == 'staged':
                            if self._named_file(source, held, 1) != record.file:
                                _deny()
                            self._require_absent(destination, held)
                        else:
                            self._require_absent(source, held)
                            self._require_absent(destination, held)
                except BaseException:
                    record.state = 'invalid'
                    raise
                finally:
                    if held is not None:
                        self._close_directory_fd(held, held_identity)
            # Error cleanup may precede the producer's finally-close. Withdraw
            # every write right first, rather than deleting a live writer's name.
            if record.state == 'staged' and not record.frozen:
                self._freeze_artifact(source, destination)
            yield record
        finally:
            with self._lock:
                self._local.artifact = previous

    def _artifact_cleanup_pair(self, names: tuple[str, ...]) -> tuple[str, str] | None:
        """Classify registered artifacts without licensing an unknown UUID."""
        with self._lock:
            self._artifact_authority()
            if (type(names) is not tuple or len(names) not in (1, 2)
                    or any(type(name) is not str or Path(name).name != name
                           or name in ('', '.', '..') for name in names)):
                _deny()
            records = [self._publications.get(self._uploads / name) for name in names]
            artifacts = [record for record in records
                         if record is not None and record.artifact is not None]
            if not artifacts:
                # Preserve the legacy API .UUID.staging -> UUID.pdf protocol,
                # but a missing/unknown suffix-pair is never an artifact grant.
                api_pair = len(names) == 2 and _UUID4_STAGING.fullmatch(names[0]) is not None
                if not api_pair and any(
                        _ARTIFACT_STAGING.fullmatch(name) is not None
                        or _ARTIFACT_STAGING.fullmatch('.' + name + '.staging') is not None
                        for name in names) and not any(records):
                    _deny()
                return None
            record = artifacts[0]
            if (any(item is not record for item in records)
                    or names not in ((record.source, record.destination), (record.destination,))):
                _deny()
            return record.source, record.destination

    def _fd_path(self, fd: int) -> Path:
        try:
            fd = self._evidence_fd(fd)
            if sys.platform == 'darwin':
                value = fcntl.fcntl(fd, 50, bytes(1024)).split(b'\0', 1)[0]
                return Path(os.fsdecode(value))
            if sys.platform.startswith('linux'):
                return Path(os.readlink('/proc/self/fd/' + str(fd)))
        except (OSError, ValueError, TypeError):
            _deny()
        raise RuntimeError('E2E_CONTROL: unsupported descriptor ownership platform') from None

    def _resolve(self, value, directory_fd=None) -> Path:
        try:
            if type(value) in (int, _OwnedFD):
                candidate = self._fd_path(self._evidence_fd(value))
            else:
                candidate = Path(os.fsdecode(value))
                if not candidate.is_absolute():
                    parent = (self._fd_path(directory_fd)
                              if directory_fd not in (-1, None) else Path.cwd())
                    candidate = parent / candidate
            candidate = Path(os.path.abspath(candidate))
        except (OSError, ValueError, TypeError):
            _deny()
        if not any(candidate == root or candidate.is_relative_to(root) for root in self._roots):
            raise RuntimeError(_OUTSIDE_ERROR) from None
        return candidate

    def _publication_for(self, candidate: Path, directory_fd=None, name=None):
        result = self._publications.get(candidate)
        if result is not None:
            return result
        try:
            if directory_fd is not None and name is not None:
                directory_fd = self._evidence_fd(directory_fd)
            if type(directory_fd) is int and directory_fd >= 0 and name is not None:
                info = os.fstat(directory_fd)
                result = self._names.get((info.st_dev, info.st_ino, os.fsdecode(name)))
                if result is not None:
                    return result
            # Also recognize a held directory renamed by an external actor.
            info = candidate.parent.lstat()
            return self._names.get((info.st_dev, info.st_ino, candidate.name))
        except (OSError, ValueError, TypeError):
            return None

    def _checked(self, value, directory_fd=None, *, publication=None) -> Path:
        candidate = self._resolve(value, directory_fd)
        root = next(root for root in self._roots
                    if candidate == root or candidate.is_relative_to(root))
        current = root
        for part in ('', *candidate.relative_to(root).parts):
            current = current / part if part else current
            try:
                info = current.lstat()
            except FileNotFoundError:
                continue
            if (stat.S_ISLNK(info.st_mode) or info.st_uid != os.getuid()
                    or (stat.S_ISREG(info.st_mode) and info.st_nlink != 1)):
                _deny()
        record = self._publication_for(candidate, directory_fd, value)
        if record is not None and record is not publication:
            # A replacement with nlink1 is not safe cleanup of the old pair.
            record.state = 'invalid'
            _deny()
        return candidate

    def _uploads_target(self, candidate: Path) -> bool:
        return candidate == self._uploads or candidate.is_relative_to(self._uploads)

    def _has_writer(self, name: str) -> bool:
        return any(writer.name == name for writer in self._writers.values())

    def _directory(self, fd: int, record: _Publication | None = None) -> tuple:
        try:
            fd = self._evidence_fd(fd)
            if fd < 0 or self._fd_path(fd) != self._uploads:
                _deny()
            self._checked(self._uploads)
            held = os.fstat(fd)
            named = self._uploads.lstat()
            storage = self._storage.lstat()
            for info in (held, named, storage):
                if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                        or stat.S_IMODE(info.st_mode) != 0o700):
                    _deny()
            identity = _directory_identity(held)
            storage_identity = _directory_identity(storage)
            if identity != _directory_identity(named):
                _deny()
            if record is not None and (identity != record.directory
                                       or storage_identity != record.storage):
                _deny()
            return identity, storage_identity
        except OSError:
            _deny()

    def _file(self, info: os.stat_result, links: int) -> tuple:
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != links):
            _deny()
        return _file_identity(info)

    def _named_file(self, name: str, fd: int, links: int) -> tuple:
        try:
            relative = self._file(os.stat(name, dir_fd=fd, follow_symlinks=False), links)
            absolute = self._file((self._uploads / name).lstat(), links)
            if relative != absolute:
                _deny()
            return relative
        except OSError:
            _deny()

    def _require_absent(self, name: str, fd: int) -> None:
        try:
            os.stat(name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            return
        except OSError:
            _deny()
        _deny()

    def _verify_staged(self, record: _Publication, fd: int) -> None:
        self._directory(fd, record)
        if self._has_writer(record.source) or self._named_file(record.source, fd, 1) != record.file:
            _deny()

    def _verify_link(self, record: _Publication, fd: int) -> None:
        self._verify_staged(record, fd)
        if record.destination_blocked:
            raise FileExistsError(errno.EEXIST,
                                  'E2E_CONTROL: upload destination already exists') from None
        try:
            os.stat(record.destination, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            return
        except OSError:
            _deny()
        # No-overwrite failure consumes no link permit, but protects this name
        # from the production rollback's subsequent (staging, final) cleanup.
        record.destination_blocked = True
        raise FileExistsError(errno.EEXIST, 'E2E_CONTROL: upload destination already exists') from None

    def _verify_pair(self, record: _Publication, fd: int) -> None:
        self._directory(fd, record)
        if (self._named_file(record.source, fd, 2) != record.file
                or self._named_file(record.destination, fd, 2) != record.file):
            _deny()

    def _verify_final(self, record: _Publication, fd: int) -> None:
        self._directory(fd, record)
        try:
            os.stat(record.source, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            _deny()
        if self._named_file(record.destination, fd, 1) != record.file:
            _deny()

    def _remember(self, record: _Publication) -> None:
        self._consumed.add(record.source)
        for name in (record.source, record.destination):
            self._publications[self._uploads / name] = record
            self._names[(*record.directory[:2], name)] = record

    def _retire(self, record: _Publication) -> None:
        # Consuming the nlink2 permit must not discard the final's identity.
        # Retain deny-only names after cleanup: a reused UUID is not our file.
        record.state = 'removed'
        if record.artifact is None:
            record.file = None

    def _process_fds(self) -> set[int]:
        """Include descriptors made through saved dup/fcntl references."""
        if sys.platform == 'darwin':
            directory = '/dev/fd'
        elif sys.platform.startswith('linux'):
            directory = '/proc/self/fd'
        else:
            _deny()
        try:
            return {int(name) for name in os.listdir(directory) if name.isdecimal()}
        except (OSError, ValueError):
            _deny()

    def _inode_fd(self, fd: int, identity: tuple) -> bool:
        try:
            info = os.fstat(fd)
            return (info.st_dev, info.st_ino) == identity[:2]
        except OSError:
            return False

    def _close_file_fd(self, fd: int, identity: tuple) -> None:
        # Internal raw temporaries use the identity captured at allocation, not
        # a later public lease associated with the same descriptor number.
        if identity is None:
            _deny()
        lease = self._fd_leases.get(fd)
        if lease is not None and lease.identity[:2] != identity[:2]:
            _deny()
        if not self._inode_fd(fd, identity):
            _deny()
        self._close(fd)
        self._retire_fd(fd, identity, lease)

    def _close_directory_fd(self, fd: int, identity: tuple) -> None:
        # Metadata changes deny authority, not release of our own descriptor.
        try:
            self._close_file_fd(fd, identity)
        except OSError:
            _deny()

    def _drop_artifact_writers(self, record: _Publication) -> None:
        directories = {}
        for fd, writer in tuple(self._writers.items()):
            if writer.publication is record:
                self._writers.pop(fd, None)
                directories[writer.directory_fd] = writer.directory
        failed = False
        for fd, identity in directories.items():
            try:
                self._close_directory_fd(fd, identity)
            except BaseException:
                failed = True
        if failed:
            _deny()

    def _freeze_artifact(self, source: str, destination: str, *, file_fd=None,
                         device=None, inode=None) -> None:
        """Withdraw all write rights before granting a suffix-pair link."""
        with self._lock:
            call = self._artifact_ticket()
            record = call.publication
            if (record is None or record.source != source or record.destination != destination
                    or record.state != 'staged' or record.artifact != call.producer):
                _deny()
            held = readonly = None
            held_identity = readonly_identity = None
            identities = {}
            began = False
            try:
                held = self._allocate_internal_fd(self._open(self._uploads, _DIRECTORY_FLAGS))
                held_identity = _directory_identity(os.fstat(held))
                self._directory(held, record)
                if self._named_file(source, held, 1) != record.file:
                    _deny()
                if file_fd is not None:
                    file_fd = self._fd_number(file_fd)
                    if (type(device) is not int or type(inode) is not int
                            or (device, inode) != record.file[:2]
                            or self._file(os.fstat(file_fd), 1) != record.file):
                        _deny()
                if record.frozen:
                    if self._has_writer(source):
                        _deny()
                    if file_fd is not None:
                        self._frozen_file(file_fd, self._frozen_fds.get(file_fd))
                    return
                for fd, writer in self._writers.items():
                    if writer.publication is record:
                        self._writer_file(fd, writer)
                readonly = self._open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                                      dir_fd=held)
                readonly_identity = _file_identity(os.fstat(readonly))
                self._created_fd(readonly)
                if self._file(os.fstat(readonly), 1) != record.file:
                    _deny()
                expected = os.O_RDWR if call.producer == 'mineru' else os.O_WRONLY
                for fd in self._process_fds():
                    if not self._inode_fd(fd, record.file):
                        continue
                    flags = fcntl.fcntl(fd, fcntl.F_GETFL)
                    if flags & os.O_ACCMODE == os.O_RDONLY:
                        continue
                    if (flags & os.O_ACCMODE != expected or flags & os.O_APPEND
                            or self._file(os.fstat(fd), 1) != record.file):
                        _deny()
                    identities[fd] = (os.lseek(fd, 0, os.SEEK_CUR), os.get_inheritable(fd))
                tracked = {fd for fd, writer in self._writers.items()
                           if writer.publication is record}
                if (not tracked.issubset(identities)
                        or (file_fd is not None and file_fd not in identities)):
                    _deny()
                offsets = {offset for offset, _inheritable in identities.values()}
                if len(offsets) > 1:
                    # Real producer duplicates share an offset. An independent
                    # writable open description is outside this bounded contract.
                    _deny()
                if offsets:
                    os.lseek(readonly, offsets.pop(), os.SEEK_SET)
                self._artifact_ticket(record)
                self._directory(held, record)
                if self._named_file(source, held, 1) != record.file:
                    _deny()
                began = True
                for fd, (offset, inheritable) in identities.items():
                    if (not self._inode_fd(fd, record.file)
                            or self._file(os.fstat(fd), 1) != record.file
                            or os.lseek(fd, 0, os.SEEK_CUR) != offset):
                        _deny()
                    self._dup2(readonly, fd, inheritable=inheritable)
                    if (self._file(os.fstat(fd), 1) != record.file
                            or fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE != os.O_RDONLY):
                        _deny()
                    self._remember_frozen_fd(fd, _FrozenFD(record, record.file))
                # The second scan catches a saved dup not present in the first
                # snapshot. No nlink2 permit exists until this check succeeds.
                for fd in self._process_fds():
                    if (self._inode_fd(fd, record.file)
                            and fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE != os.O_RDONLY):
                        _deny()
                self._artifact_ticket(record)
                self._directory(held, record)
                if (self._named_file(source, held, 1) != record.file
                        or self._file(os.fstat(readonly), 1) != record.file):
                    _deny()
                record.frozen = True
                self._drop_artifact_writers(record)
            except BaseException as error:
                record.state = 'invalid'
                if began:
                    # Partial downgrade never grants publication. Close only
                    # still-owned writable identities; leave names as evidence.
                    try:
                        candidates = self._process_fds() | set(identities)
                    except BaseException:
                        candidates = set(identities)
                    candidates |= {fd for fd, writer in self._writers.items()
                                   if writer.publication is record}
                    for fd in candidates - {readonly}:
                        # Remember closed/reused original slots too. The real
                        # producer's finally must not close a later foreign FD.
                        if fd in identities or self._inode_fd(fd, record.file):
                            self._remember_frozen_fd(fd, _FrozenFD(record, record.file))
                        if self._inode_fd(fd, record.file):
                            try:
                                if fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE != os.O_RDONLY:
                                    self._close_file_fd(fd, record.file)
                            except OSError:
                                pass
                    self._drop_artifact_writers(record)
                else:
                    # The real producer's finally-close still owns these slots.
                    for writer in self._writers.values():
                        if writer.publication is record:
                            writer.invalid = True
                if isinstance(error, OSError):
                    _deny()
                raise
            finally:
                try:
                    if readonly is not None:
                        if readonly_identity is None or not self._inode_fd(readonly, readonly_identity):
                            _deny()
                        self._close_file_fd(readonly, readonly_identity)
                finally:
                    if held is not None:
                        self._close_directory_fd(held, held_identity)

    def _frozen_file(self, fd: int, frozen: _FrozenFD | None) -> tuple:
        if frozen is None:
            _deny()
        record = frozen.publication
        self._record_live(record)
        if record.state not in ('staged', 'pending', 'published', 'staging_removed', 'removed'):
            _deny()
        links = (2 if record.state == 'pending' else
                 0 if record.state in ('staging_removed', 'removed') else 1)
        try:
            identity = self._file(os.fstat(fd), links)
            if (identity != frozen.file or not record.frozen
                    or fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE != os.O_RDONLY):
                _deny()
            if links:
                held = self._allocate_internal_fd(self._open(self._uploads, _DIRECTORY_FLAGS))
                held_identity = _directory_identity(os.fstat(held))
                try:
                    self._directory(held, record)
                    if record.state == 'pending':
                        self._verify_pair(record, held)
                    elif record.state == 'published':
                        self._verify_final(record, held)
                    elif self._named_file(record.source, held, 1) != identity:
                        _deny()
                finally:
                    self._close_directory_fd(held, held_identity)
            return identity
        except OSError:
            _deny()

    def _syscall(self, event: str, args: tuple, record: _Publication, fd: int, operation):
        if getattr(self._local, 'syscall', None) is not None:
            _deny()
        ticket = _Syscall(event, args, record, fd)
        self._local.syscall = ticket
        try:
            result = operation()
            if not ticket.used:
                _deny()
            return result
        finally:
            self._local.syscall = None

    def link(self, source, destination, *, src_dir_fd=None, dst_dir_fd=None,
             follow_symlinks=True) -> None:
        with self._lock:
            src_dir_fd = self._public_directory_fd(src_dir_fd)
            dst_dir_fd = self._public_directory_fd(dst_dir_fd)
            self._live()
            try:
                source_name, destination_name = os.fsdecode(source), os.fsdecode(destination)
            except (ValueError, TypeError):
                _deny()
            # Classify an outside target before rejecting an in-root basename.
            # Resolution grants no syscall or publication capability.
            source_path = self._resolve(source_name, src_dir_fd)
            destination_path = self._resolve(destination_name, dst_dir_fd)
            record = self._publication_for(source_path, src_dir_fd, source_name)
            if record is not None and record.artifact is not None:
                call = self._artifact_ticket(record)
                match = _ARTIFACT_STAGING.fullmatch(source_name)
                if (call.cleanup or not record.frozen or match is None
                        or match[2] != call.suffix or destination_name != match[1] + match[2]):
                    _deny()
            else:
                # API uploads retain the original WRONLY/closed-writer contract.
                self._live(publication=True)
                match = _UUID4_STAGING.fullmatch(source_name)
                if match is None or destination_name != match[1] + '.pdf':
                    _deny()
            if follow_symlinks is not False or self._has_writer(source_name):
                _deny()
            directory, storage = self._directory(src_dir_fd)
            if self._directory(dst_dir_fd) != (directory, storage):
                _deny()
            other = self._publication_for(destination_path, dst_dir_fd, destination_name)
            if (record is None and (source_name in self._consumed or other is not None)):
                _deny()
            if record is not None and (record.state != 'staged' or other is not record
                                       or record.source != source_name
                                       or record.destination != destination_name):
                _deny()
            self._checked(source_name, src_dir_fd, publication=record)
            self._checked(destination_name, dst_dir_fd, publication=record)
            held = source_fd = None
            held_identity = source_identity = None
            began = False
            try:
                held = self._allocate_internal_fd(self._dup(src_dir_fd))
                held_identity = _directory_identity(os.fstat(held))
                self._directory(held, record)
                source_fd = self._open(source_name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                                       dir_fd=held)
                source_identity = _file_identity(os.fstat(source_fd))
                self._created_fd(source_fd)
                identity = self._file(os.fstat(source_fd), 1)
                if record is None:
                    record = _Publication(source_name, destination_name, directory, storage, identity)
                    self._remember(record)
                elif record.file != identity:
                    _deny()
                # Register cleanup protection before checking no-overwrite.
                # An existing final never belongs to this upload.
                self._verify_link(record, held)
                record.state = 'linking'
                began = True
                self._syscall('os.link', (source_name, destination_name, held, held), record, held,
                              lambda: self._link(source_name, destination_name,
                                                 src_dir_fd=held, dst_dir_fd=held,
                                                 follow_symlinks=False))
                self._record_live(record)
                if record.artifact is not None:
                    self._artifact_ticket(record)
                self._verify_pair(record, held)
                if self._file(os.fstat(source_fd), 2) != identity:
                    _deny()
                record.state = 'pending'
            except BaseException as error:
                if record is not None:
                    if isinstance(error, FileExistsError) and not began:
                        record.state = 'staged'
                        record.destination_blocked = True
                    else:
                        # Invalid records retain names only to reject cleanup.
                        record.state = 'invalid'
                if isinstance(error, FileExistsError):
                    raise FileExistsError(errno.EEXIST,
                                          'E2E_CONTROL: upload destination already exists') from None
                if isinstance(error, OSError):
                    _deny()
                raise
            finally:
                try:
                    if source_fd is not None:
                        self._close_file_fd(source_fd, source_identity)
                finally:
                    if held is not None:
                        self._close_directory_fd(held, held_identity)

    def _verify_remove(self, record: _Publication, fd: int, name: str) -> None:
        if record.state == 'staged' and name == record.source:
            self._verify_staged(record, fd)
        elif record.state == 'pending' and name == record.source:
            self._verify_pair(record, fd)
        elif record.state == 'published' and name == record.destination:
            self._verify_final(record, fd)
        else:
            _deny()

    def _unlink_name(self, value, directory_fd, original) -> None:
        with self._lock:
            directory_fd = self._public_directory_fd(directory_fd)
            self._live()
            candidate = self._resolve(value, directory_fd)
            record = self._publication_for(candidate, directory_fd, value)
            if record is None and not self._uploads_target(candidate):
                self._checked(value, directory_fd)
                return original(value, dir_fd=directory_fd)
            held = source_fd = None
            held_identity = source_identity = None
            try:
                if record is not None and record.artifact is not None:
                    call = self._artifact_ticket(record)
                    if not call.cleanup and record.state != 'pending':
                        _deny()
                else:
                    self._live(publication=True)
                name = os.fsdecode(value)
                if (type(directory_fd) is not int or directory_fd < 0
                        or candidate.parent != self._uploads or name != candidate.name):
                    _deny()
                directory, storage = self._directory(directory_fd, record)
                held = self._allocate_internal_fd(self._dup(directory_fd))
                held_identity = _directory_identity(os.fstat(held))
                self._directory(held, record)
                if record is None:
                    # The production error path can clean a stage before any
                    # link attempt. Protect its final name before the first
                    # unlink, rather than trusting that name at the second one.
                    match = _UUID4_STAGING.fullmatch(name)
                    if match is None or name in self._consumed or self._has_writer(name):
                        _deny()
                    self._checked(name, held)
                    try:
                        source_fd = self._open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                                               dir_fd=held)
                    except FileNotFoundError:
                        record = _Publication(name, match[1] + '.pdf', directory, storage, None,
                                              state='staging_removed', destination_blocked=True)
                        self._remember(record)
                        self._require_absent(name, held)
                        return
                    source_identity = _file_identity(os.fstat(source_fd))
                    self._created_fd(source_fd)
                    identity = self._file(os.fstat(source_fd), 1)
                    if self._named_file(name, held, 1) != identity:
                        _deny()
                    record = _Publication(name, match[1] + '.pdf', directory, storage, identity)
                    self._remember(record)
                    try:
                        os.stat(record.destination, dir_fd=held, follow_symlinks=False)
                    except FileNotFoundError:
                        pass
                    else:
                        record.destination_blocked = True
                if record.state == 'published' and name == record.source:
                    # No syscall on an absent name: an unknown replacement
                    # must never be removed by an ENOENT-cleanup retry.
                    self._verify_final(record, held)
                    return
                if record.state == 'staging_removed':
                    self._require_absent(record.source, held)
                    if name == record.source:
                        return
                    if name != record.destination or record.destination_blocked:
                        _deny()
                    self._require_absent(record.destination, held)
                    self._retire(record)
                    return
                if record.state == 'removed':
                    self._require_absent(record.source, held)
                    self._require_absent(record.destination, held)
                    if name not in (record.source, record.destination):
                        _deny()
                    return
                self._verify_remove(record, held, name)
                links = 2 if record.state == 'pending' else 1
                if source_fd is None:
                    source_fd = self._open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                                           dir_fd=held)
                    source_identity = _file_identity(os.fstat(source_fd))
                    self._created_fd(source_fd)
                if self._file(os.fstat(source_fd), links) != record.file:
                    _deny()
                previous = record.state
                self._syscall('os.remove', (name, held), record, held,
                              lambda: original(name, dir_fd=held))
                self._record_live(record)
                if record.artifact is not None:
                    self._artifact_ticket(record)
                self._directory(held, record)
                self._require_absent(name, held)
                if previous == 'pending':
                    self._verify_final(record, held)
                    if self._file(os.fstat(source_fd), 1) != record.file:
                        _deny()
                    # Retire only the nlink2 permit. The final's identity stays
                    # available for the later rollback cleanup syscall.
                    record.state = 'published'
                else:
                    if self._file(os.fstat(source_fd), 0) != record.file:
                        _deny()
                    if previous == 'staged':
                        record.state = 'staging_removed'
                    else:
                        self._require_absent(record.source, held)
                        self._retire(record)
            except BaseException as error:
                if record is not None:
                    record.state = 'invalid'
                if isinstance(error, OSError):
                    _deny()
                raise
            finally:
                try:
                    if source_fd is not None:
                        self._close_file_fd(source_fd, source_identity)
                finally:
                    if held is not None:
                        self._close_directory_fd(held, held_identity)

    def unlink(self, value, *, dir_fd=None) -> None:
        return self._unlink_name(value, dir_fd, self._unlink)

    def remove(self, value, *, dir_fd=None) -> None:
        return self._unlink_name(value, dir_fd, self._remove)

    def _invalidate_writer(self, writer: _UploadWriter) -> None:
        writer.invalid = True
        if writer.publication is not None:
            writer.publication.state = 'invalid'

    def _writer_file(self, fd: int, writer: _UploadWriter, *, changed=False,
                     evidence=False) -> tuple:
        """Verify a live, unlinked writer; only our write syscall may change bytes."""
        if writer.invalid:
            _deny()
        try:
            if evidence:
                self._live()
                if writer.publication is not None and writer.publication.artifact is not None:
                    self._artifact_authority()
            elif writer.publication is not None and writer.publication.artifact is not None:
                self._artifact_ticket(writer.publication)
            else:
                self._live(publication=True)
            if self._directory(writer.directory_fd) != (writer.directory, writer.storage):
                _deny()
            identity = self._file(os.fstat(fd), 1)
            if (self._named_file(writer.name, writer.directory_fd, 1) != identity
                    or (identity[:4] if changed else identity)
                    != (writer.file[:4] if changed else writer.file)):
                _deny()
            flags = fcntl.fcntl(fd, fcntl.F_GETFL)
            if flags & os.O_ACCMODE != writer.access or flags & os.O_APPEND:
                _deny()
            record = writer.publication
            if record is not None and (record.state != 'staged' or record.file != writer.file
                                       or record.directory != writer.directory
                                       or record.storage != writer.storage):
                _deny()
            return identity
        except OSError:
            _deny()

    def _artifact_fd(self, fd: int) -> bool:
        """Recognize readonly aliases made with a pre-saved dup reference."""
        if fd in self._frozen_fds:
            return True
        if fd in self._writers:
            return False
        try:
            info = os.fstat(fd)
        except OSError:
            return False
        return any(record.artifact is not None and record.frozen
                   and record.file == _file_identity(info)
                   for record in self._publications.values())

    def _untracked_upload_writer(self, fd: int) -> bool:
        # Streams/pipes and non-upload descriptors keep their existing behavior.
        # An inherited/saved writable upload FD is never a new write capability.
        try:
            info = os.fstat(fd)
            return (stat.S_ISREG(info.st_mode)
                    and fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE != os.O_RDONLY
                    and self._uploads_target(self._fd_path(fd)))
        except OSError:
            _deny()

    def _create_upload(self, candidate: Path, flags: int, mode: int, directory_fd) -> int:
        artifact_match = _ARTIFACT_STAGING.fullmatch(candidate.name)
        call = getattr(self._local, 'artifact', None)
        access = os.O_WRONLY
        destination = None
        if call is not None or artifact_match is not None:
            call = self._artifact_ticket()
            if (call.used or call.cleanup or artifact_match is None
                    or artifact_match[2] != call.suffix
                    or type(directory_fd) is not int or directory_fd < 0):
                _deny()
            access = os.O_RDWR if call.producer == 'mineru' else os.O_WRONLY
            destination = artifact_match[1] + artifact_match[2]
        else:
            self._live(publication=True)
        required = access | os.O_CREAT | os.O_EXCL
        allowed = ((access | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                    | getattr(os, 'O_CLOEXEC', 0)) if call is not None else _UPLOAD_CREATE_FLAGS)
        if (candidate.parent != self._uploads or mode != 0o600
                or flags & required != required or flags & os.O_ACCMODE != access
                or flags & ~allowed or (call is not None and not flags & os.O_NOFOLLOW)
                or candidate.name in ('', '.', '..') or self._has_writer(candidate.name)
                or self._publication_for(candidate, directory_fd, candidate.name) is not None):
            _deny()
        match = artifact_match if call is not None else _UUID4_STAGING.fullmatch(candidate.name)
        if match is not None and candidate.name in self._consumed:
            _deny()
        if destination is not None and self._publications.get(self._uploads / destination) is not None:
            _deny()
        held = fd = None
        held_identity = file_identity = None
        record = writer = None
        try:
            held = self._allocate_internal_fd(
                self._open(self._uploads, _DIRECTORY_FLAGS)
                if directory_fd is None else self._dup(directory_fd))
            held_identity = _directory_identity(os.fstat(held))
            directory, storage = self._directory(held)
            self._checked(candidate.name, held)
            self._require_absent(candidate.name, held)
            if getattr(self._local, 'write_open', None) is not None:
                _deny()
            if call is not None:
                self._artifact_ticket()
                call.used = True
            ticket = _WriteOpen(candidate.name, flags | os.O_NOFOLLOW
                                | getattr(os, 'O_CLOEXEC', 0), held, directory, storage,
                                artifact=call)
            self._local.write_open = ticket
            try:
                fd = self._open(candidate.name, ticket.flags, 0o600, dir_fd=held)
                file_identity = _file_identity(os.fstat(fd))
                self._created_fd(fd)
                if not ticket.used:
                    _deny()
            finally:
                self._local.write_open = None
            # A successfully-created UUID immediately acquires cleanup identity.
            # If postchecks fail, retain a deny-only record, not permission to
            # remove whichever file an external actor left at that name.
            if match is not None:
                record = _Publication(candidate.name, destination or match[1] + '.pdf',
                                      directory, storage, None, state='invalid',
                                      artifact=call.producer if call is not None else None)
                self._remember(record)
                if call is not None:
                    call.publication = record
            if call is not None:
                self._artifact_ticket(record)
            else:
                self._live(publication=True)
            if self._directory(held) != (directory, storage):
                _deny()
            identity = self._file(os.fstat(fd), 1)
            if self._named_file(candidate.name, held, 1) != identity:
                _deny()
            if record is not None:
                record.file, record.state = identity, 'staged'
            writer = _UploadWriter(candidate.name, held, directory, storage, identity, record,
                                   access=access)
            self._writer_file(fd, writer)
            result = self._issue_fd(fd, identity, writer=writer)
            fd, held = None, None
            return result
        except BaseException as error:
            if record is not None:
                record.state = 'invalid'
            if writer is not None:
                writer.invalid = True
                for writer_fd, value in tuple(self._writers.items()):
                    if value is writer:
                        self._writers.pop(writer_fd, None)
            elif fd is not None:
                self._writers.pop(fd, None)
            if isinstance(error, OSError):
                _deny()
            raise
        finally:
            try:
                if fd is not None:
                    self._close_file_fd(fd, file_identity)
            finally:
                if held is not None:
                    self._close_directory_fd(held, held_identity)

    def open(self, value, flags, mode=0o777, *, dir_fd=None):
        with self._lock:
            if type(flags) is not int:
                _deny()
            dir_fd = self._public_directory_fd(dir_fd)
            if flags & _WRITE_FLAGS:
                self._live()
                candidate = self._resolve(value, dir_fd)
                if self._uploads_target(candidate):
                    # No truncate/reopen of uploads, including saved builtin/io
                    # references. Fresh raw EXCL creation is the only write-open.
                    return self._create_upload(candidate, flags, mode, dir_fd)
                value = self._checked(value, dir_fd)
                dir_fd = None
                flags |= os.O_NOFOLLOW
            descriptor = self._open(value, flags, mode, dir_fd=dir_fd)
            info = os.fstat(descriptor)
            identity = info.st_dev, info.st_ino
            try:
                return self._issue_fd(descriptor, identity)
            except BaseException:
                self._close_file_fd(descriptor, identity)
                raise

    def write(self, fd, data):
        with self._lock:
            # Reject an old handle before selecting a successor's writer.
            fd = self._fd_number(fd)
            if self._artifact_fd(fd):
                self._artifact_authority()
                _deny()
            writer = self._writers.get(fd)
            if writer is None:
                if self._untracked_upload_writer(fd):
                    _deny()
                return self._write(fd, data)
            try:
                self._writer_file(fd, writer)
                result = self._write(fd, data)
                identity = self._writer_file(fd, writer, changed=True)
                writer.file = identity
                if writer.publication is not None:
                    writer.publication.file = identity
                return result
            except BaseException as error:
                self._invalidate_writer(writer)
                if isinstance(error, OSError):
                    _deny()
                raise

    def dup(self, fd):
        with self._lock:
            fd = self._fd_number(fd)
            if self._artifact_fd(fd):
                self._artifact_authority()
                _deny()
            writer = self._writers.get(fd)
            if writer is None and self._untracked_upload_writer(fd):
                _deny()
            duplicate = identity = None
            try:
                if writer is not None:
                    identity = self._writer_file(fd, writer)
                else:
                    info = os.fstat(fd)
                    identity = info.st_dev, info.st_ino
                duplicate = self._dup(fd)
                self._created_fd(duplicate)
                if writer is not None:
                    self._writer_file(duplicate, writer)
                return self._issue_fd(duplicate, identity, writer=writer)
            except BaseException as error:
                if writer is not None:
                    self._invalidate_writer(writer)
                if duplicate is not None:
                    self._close_file_fd(duplicate, identity)
                if writer is not None and isinstance(error, OSError):
                    _deny()
                raise

    def dup2(self, fd, fd2, inheritable=True):
        with self._lock:
            # Both arguments are admitted before either current writer is read.
            fd, fd2 = self._fd_number(fd), self._fd_number(fd2)
            if self._artifact_fd(fd) or self._artifact_fd(fd2):
                self._artifact_authority()
                _deny()
            # Never silently close another live writer or its held directory.
            if ((fd2 in self._writers and fd2 != fd)
                    or any(value.directory_fd == fd2 for value in self._writers.values())):
                _deny()
            writer = self._writers.get(fd)
            if writer is None and self._untracked_upload_writer(fd):
                _deny()
            result = identity = None
            try:
                if writer is not None:
                    identity = self._writer_file(fd, writer)
                else:
                    info = os.fstat(fd)
                    identity = info.st_dev, info.st_ino
                result = self._dup2(fd, fd2, inheritable=inheritable)
                if result == fd:
                    # dup2(fd, fd) did not replace an open description. Keep its
                    # current object rather than abandoning this live writer.
                    if writer is not None:
                        self._writer_file(result, writer)
                    lease = self._fd_leases.get(result)
                    if lease is not None:
                        return lease.token
                else:
                    self._created_fd(result)
                    if writer is not None:
                        self._writer_file(result, writer)
                return self._issue_fd(result, identity, writer=writer)
            except BaseException as error:
                if writer is not None:
                    self._invalidate_writer(writer)
                if result is not None and result != fd:
                    self._close_file_fd(result, identity)
                if writer is not None and isinstance(error, OSError):
                    _deny()
                raise

    def close(self, fd) -> None:
        with self._lock:
            # A delayed finally from A must fail before inspecting, invalidating
            # or closing the writer for B at the same numeric descriptor.
            fd = self._fd_number(fd)
            lease = self._fd_leases.get(fd)
            frozen = self._frozen_fds.get(fd)
            if frozen is not None:
                failed = False
                try:
                    self._frozen_file(fd, frozen)
                except BaseException:
                    frozen.publication.state = 'invalid'
                    failed = True
                try:
                    # Retire this lease only after closing its own inode. The
                    # numeric deny survives both a close and a successor open.
                    self._close_file_fd(fd, frozen.file)
                except BaseException:
                    frozen.publication.state = 'invalid'
                    failed = True
                if failed:
                    _deny()
                return
            writer = self._writers.get(fd)
            if writer is None:
                if lease is None:
                    # Ordinary unissued streams keep their native lifecycle.
                    # Old owned numeric slots were already rejected above.
                    return self._close(fd)
                return self._close_file_fd(fd, lease.identity)
            failed = False
            try:
                self._writer_file(fd, writer)
            except BaseException:
                self._invalidate_writer(writer)
                failed = True
            try:
                # Closing our old inode is safe even when its name was replaced;
                # closing a reused descriptor for an unknown inode is not.
                self._close_file_fd(fd, writer.file)
            except BaseException:
                self._invalidate_writer(writer)
                failed = True
            finally:
                self._writers.pop(fd, None)
                if not any(value is writer for value in self._writers.values()):
                    try:
                        if not writer.invalid:
                            if writer.publication is not None and writer.publication.artifact is not None:
                                self._artifact_ticket(writer.publication)
                            else:
                                self._live(publication=True)
                            if (self._directory(writer.directory_fd)
                                    != (writer.directory, writer.storage)
                                    or self._named_file(writer.name, writer.directory_fd, 1)
                                    != writer.file):
                                _deny()
                    except BaseException:
                        self._invalidate_writer(writer)
                        failed = True
                    finally:
                        try:
                            self._close_directory_fd(writer.directory_fd, writer.directory)
                        except BaseException:
                            self._invalidate_writer(writer)
                            failed = True
            if failed:
                _deny()

    def _audit_write_open(self, args) -> bool:
        ticket = getattr(self._local, 'write_open', None)
        if (ticket is None or ticket.used or len(args) != 3 or args[0] != ticket.name
                or args[1] is not None or type(args[2]) is not int
                or args[2] | getattr(os, 'O_CLOEXEC', 0) != ticket.flags):
            return False
        if ticket.artifact is not None:
            if self._artifact_ticket() is not ticket.artifact or not ticket.artifact.used:
                _deny()
        else:
            self._live(publication=True)
        if self._directory(ticket.directory_fd) != (ticket.directory, ticket.storage):
            _deny()
        self._checked(ticket.name, ticket.directory_fd)
        self._require_absent(ticket.name, ticket.directory_fd)
        ticket.used = True
        return True

    def _check_publication_rmdir(self, candidate: Path) -> None:
        records = {id(record): record for path, record in self._publications.items()
                   if path.is_relative_to(candidate)}
        publication_root = candidate in (self._storage, self._uploads)
        if not records and not publication_root:
            return
        self._live()
        call = getattr(self._local, 'artifact', None)
        if call is not None:
            call = self._artifact_ticket()
            if not call.cleanup or call.publication is None:
                _deny()
        elif self._current_purpose() == 'api':
            if records or publication_root:
                self._live(publication=True)
        elif publication_root:
            # Without a cleanup ticket a worker can only reach an inevitable
            # kernel ENOTEMPTY, never remove an empty uploads/storage directory.
            try:
                if not os.listdir(candidate):
                    _deny()
            except OSError:
                _deny()
        elif records:
            _deny()
        self._checked(self._uploads)
        held = held_identity = None
        try:
            if call is not None:
                record = call.publication
                if _directory_identity(self._storage.lstat()) != record.storage:
                    _deny()
                try:
                    self._uploads.lstat()
                except FileNotFoundError:
                    if record.state != 'removed':
                        _deny()
                else:
                    held = self._allocate_internal_fd(self._open(self._uploads, _DIRECTORY_FLAGS))
                    held_identity = _directory_identity(os.fstat(held))
                    self._directory(held, record)
            # Verified files make rmdir fail with the kernel's ENOTEMPTY. This
            # is evidence only: no other producer or API writer ticket is lent.
            for record in records.values():
                try:
                    self._live()
                    if record.artifact is not None:
                        self._artifact_authority()
                    if record.state == 'removed':
                        for name in (record.source, record.destination):
                            try:
                                (self._uploads / name).lstat()
                            except FileNotFoundError:
                                continue
                            _deny()
                        continue
                    if held is None:
                        held = self._allocate_internal_fd(self._open(self._uploads, _DIRECTORY_FLAGS))
                        held_identity = _directory_identity(os.fstat(held))
                    self._directory(held, record)
                    if record.state == 'published':
                        self._verify_final(record, held)
                    elif record.state == 'pending':
                        self._verify_pair(record, held)
                    elif record.state == 'staged' and not record.destination_blocked:
                        if self._named_file(record.source, held, 1) != record.file:
                            _deny()
                        self._require_absent(record.destination, held)
                        for fd, writer in self._writers.items():
                            if writer.publication is record:
                                self._writer_file(fd, writer, evidence=True)
                    else:
                        _deny()
                except BaseException as error:
                    record.state = 'invalid'
                    if isinstance(error, OSError):
                        _deny()
                    raise
        except OSError:
            _deny()
        finally:
            if held is not None:
                self._close_directory_fd(held, held_identity)

    def audit(self, event, args) -> None:
        if event in ('subprocess.Popen', 'os.system', 'os.fork', 'os.forkpty',
                     'os.posix_spawn', 'os.exec'):
            raise RuntimeError('E2E_CONTROL: backend child executables are not granted') from None
        if event in ('os.symlink', 'os.truncate', 'os.ftruncate'):
            raise RuntimeError('E2E_CONTROL: unsupported storage mutation primitive') from None
        with self._lock:
            if (event == 'open' and type(args[2]) is int and args[2] & _WRITE_FLAGS
                    and self._audit_write_open(args)):
                return
            ticket = getattr(self._local, 'syscall', None)
            if (ticket is not None and ticket.event == event
                    and ticket.args == args and not ticket.used):
                try:
                    self._record_live(ticket.publication)
                    if ticket.publication.artifact is not None:
                        call = self._artifact_ticket(ticket.publication)
                        if (event == 'os.link' and (call.cleanup or not ticket.publication.frozen)
                                or event == 'os.remove' and not call.cleanup
                                and ticket.publication.state != 'pending'):
                            _deny()
                    if event == 'os.link' and ticket.publication.state == 'linking':
                        self._verify_link(ticket.publication, ticket.directory_fd)
                    elif event == 'os.remove':
                        self._verify_remove(ticket.publication, ticket.directory_fd, args[0])
                    else:
                        _deny()
                    ticket.used = True
                    return
                except BaseException:
                    ticket.publication.state = 'invalid'
                    raise
            targets = []
            if event == 'open':
                if isinstance(args[2], int) and args[2] & _WRITE_FLAGS:
                    targets = [(args[0], None)]
            elif event in ('os.remove', 'os.rmdir', 'os.mkdir', 'os.chmod', 'os.chown', 'os.utime'):
                targets = [(args[0], args[-1])]
            elif event in ('os.rename', 'os.link'):
                targets = [(args[0], args[2]), (args[1], args[3])]
            if targets:
                self._live()
                for value, directory_fd in targets:
                    candidate = self._resolve(value, directory_fd)
                    if self._uploads_target(candidate):
                        if event == 'os.mkdir' and candidate == self._uploads and args[1] == 0o700:
                            call = getattr(self._local, 'artifact', None)
                            if call is None:
                                self._live(publication=True)
                            else:
                                call = self._artifact_ticket()
                                if call.used or call.cleanup:
                                    _deny()
                                storage = self._storage.lstat()
                                if (not stat.S_ISDIR(storage.st_mode) or storage.st_uid != os.getuid()
                                        or stat.S_IMODE(storage.st_mode) != 0o700):
                                    _deny()
                                try:
                                    uploads = self._uploads.lstat()
                                except FileNotFoundError:
                                    pass
                                else:
                                    if (not stat.S_ISDIR(uploads.st_mode)
                                            or uploads.st_uid != os.getuid()
                                            or stat.S_IMODE(uploads.st_mode) != 0o700):
                                        _deny()
                        elif event != 'os.rmdir':
                            # Refuse before any saved builtin/io write syscall.
                            # A refused reopen does not poison the genuine stage.
                            _deny()
                    self._checked(value, directory_fd)
                    if event == 'os.rmdir':
                        self._check_publication_rmdir(candidate)
                    elif event in ('os.rename', 'os.chmod', 'os.chown', 'os.utime'):
                        for path, record in self._publications.items():
                            if path.is_relative_to(candidate):
                                record.state = 'invalid'
                                _deny()
                if event == 'os.link':
                    # Saved builtins and generic links cannot manufacture permits.
                    _deny()

    def install(self) -> None:
        sys.addaudithook(self.audit)
        os.open = self.open
        os.link = self.link
        os.unlink = self.unlink
        os.remove = self.remove
        os.write = self.write
        os.dup = self.dup
        os.dup2 = self.dup2
        os.close = self.close


def install_storage_guard(grant: dict, *, require_context, current_purpose) -> None:
    """Install once, before application imports, using only a live role callback."""
    global _INSTALLED
    if _INSTALLED is not None:
        raise RuntimeError('E2E_CONTROL: storage guard is already installed') from None
    guard = _StorageGuard(grant, require_context, current_purpose)
    guard.install()
    _INSTALLED = guard
