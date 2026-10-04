"""POSIX descriptor-relative private manifest IO and cooperative directory lease.

Locks protect cooperating runners, not a hostile process with the same uid. No
persistent lease recovery or detached subprocess lifetime guarantee is provided.
"""
import fcntl
import json
import os
import stat
from contextlib import contextmanager
from pathlib import Path

from .model import ToolError
from .test_env_policy import validate_manifest

MANIFEST = 'test-environment-manifest.json'
MAX_BYTES = 65536
PRIVATE_MODE = 0o700
MANIFEST_MODE = 0o600


@contextmanager
def directory(runtime, create=False):
    """按描述符逐层打开 runtime 目录并校验属主与 0700 权限；create 时只新建末级目录。"""
    fd = None
    try:
        path = Path(runtime)
        if '..' in path.parts:
            raise ToolError('TEST_ENV_RUNTIME')
        path = path.absolute()
        fd = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY)
        for index, part in enumerate(path.parts[1:]):
            if create and index == len(path.parts) - 2:
                os.mkdir(part, PRIVATE_MODE, dir_fd=fd)
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != PRIVATE_MODE:
            raise ToolError('TEST_ENV_RUNTIME_MODE')
        yield fd
    except (OSError, ValueError, TypeError):
        raise ToolError('TEST_ENV_IO') from None
    finally:
        if fd is not None:
            os.close(fd)


@contextmanager
def lease(fd):
    """对目录描述符加非阻塞排他租约，已被占用时抛 TEST_ENV_LEASE。"""
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise ToolError('TEST_ENV_LEASE') from None
    try:
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ToolError('TEST_ENV_MANIFEST')
        result[key] = value
    return result


def read_manifest(fd):
    """校验目录只含清单文件，并读取其 0600 私有内容解析为合法清单。"""
    try:
        if os.listdir(fd) != [MANIFEST]:
            raise ToolError('TEST_ENV_RUNTIME_CONTENT')
        handle = os.open(MANIFEST, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(handle, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
                    info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != MANIFEST_MODE):
                raise ToolError('TEST_ENV_MANIFEST_MODE')
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ToolError('TEST_ENV_MANIFEST_SIZE')
        return validate_manifest(json.loads(raw, object_pairs_hook=_pairs))
    except (OSError, ValueError, RecursionError):
        raise ToolError('TEST_ENV_MANIFEST') from None


def write_manifest(runtime, value):
    """新建私有 runtime 目录并排他写入清单文件，返回已校验的清单。"""
    payload = validate_manifest(value)
    raw = json.dumps(payload, sort_keys=True).encode('utf-8')
    if len(raw) > MAX_BYTES:
        raise ToolError('TEST_ENV_MANIFEST_SIZE')
    # Only a new leaf directory is accepted; never chmod or adopt an existing one.
    with directory(runtime, create=True) as fd, lease(fd):
        handle = os.open(MANIFEST, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         MANIFEST_MODE, dir_fd=fd)
        with os.fdopen(handle, 'wb') as stream:
            os.fchmod(stream.fileno(), MANIFEST_MODE)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    return payload


def validate_runtime(runtime):
    """打开 runtime 目录并返回其中已校验的清单。"""
    with directory(runtime) as fd:
        return read_manifest(fd)
