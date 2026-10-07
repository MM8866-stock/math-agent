"""Read-only, curated Git/source identity. Never run status/diff or read dotenv.

Dirty means differences from frozen HEAD in the curated build inputs only, not
whole-repository cleanliness. Git tree metadata is read; Git blobs are not read.
"""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile

from .model import ToolError
from .test_env_policy import digest, fields, require

DIRECTORIES = ('backend/app', 'backend/tests', 'backend/alembic', 'backend/python_capabilities',
               'tools/migration_parity', 'backend-java/src')
FIXED = ('backend/requirements-dev.txt', 'backend/alembic.ini', 'backend/pytest.ini',
         'backend-java/pom.xml', 'backend-java/Dockerfile',
         'tools/migration_parity/fixtures/papers-read-v2.json',
         'tools/migration_parity/fixtures/stage1-rpc-v1.json',
         'tools/migration_parity/fixtures/questions.json',
         'tools/migration_parity/fixtures/stage2-edit.json',
         'tools/migration_parity/fixtures/stage2-assets.json',
         'tools/migration_parity/fixtures/stage2-delete.json',
         'tools/migration_parity/fixtures/stage2-zjw-review.json',
         'tools/migration_parity/fixtures/stage2-policy.json',
         'tools/migration_parity/fixtures/stage2-review-write.json',
         'tools/migration_parity/fixtures/stage2-review-read.json',
         'tools/migration_parity/fixtures/stage2-review-quarantine.json',
         'tools/migration_parity/fixtures/stage2-review-unbound.json',
         'tools/migration_parity/fixtures/stage2-models.json',
         'tools/migration_parity/fixtures/stage3-model-success.json',
         'tools/migration_parity/fixtures/stage3-usage-windows.json',
         'tools/migration_parity/fixtures/stage3-rpc-batches-v1.json')
FIXED += ('contracts/python_capabilities/v1/python_capabilities.proto',
          'backend/tests/rpc_fixtures/stage1_presence.json')
JAVA_RESOURCES = ('backend-java/src/main/resources/application.yml',
                  'backend-java/src/test/resources/contracts/stage1-http.json',
                  'backend-java/src/test/resources/fernet-vectors.json',
                  'backend-java/src/test/resources/binding-parameters.json',
                  'backend-java/src/test/resources/provider-targets.json',
                  'backend-java/src/test/resources/provider-operations.json',
                  'backend-java/src/test/resources/price-parsing.json',
                  'backend-java/src/test/resources/model-list.json')

MAX_FILE = 4 * 1024 * 1024
MAX_TOTAL = 32 * 1024 * 1024


def encoded(value):
    """把值编码成键排序、无多余空白的紧凑 JSON 字节。"""
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode()


def sha(data):
    """返回数据的 sha256 十六进制摘要。"""
    return hashlib.sha256(data).hexdigest()


def selected(name):
    """判断相对路径是否属于需要纳入构建身份的固定文件或源码目录。"""
    path = Path(name)
    return (name in FIXED or name in JAVA_RESOURCES or
            (name.startswith('backend-java/src/') and path.suffix == '.java') or
            (path.suffix == '.py' and '__pycache__' not in path.parts and
             any(name.startswith(d + '/') for d in DIRECTORIES)))


def _git(root, args):
    env = {key: os.environ[key] for key in ('PATH',) if key in os.environ}
    env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null', GIT_OPTIONAL_LOCKS='0')
    try:
        with tempfile.TemporaryFile() as output:
            result = subprocess.run(['git', '-C', str(root), *args], env=env, stdout=output,
                                    stderr=subprocess.DEVNULL, timeout=30)
            output.seek(0)
            raw = output.read(MAX_TOTAL + 1)
        require(result.returncode == 0 and len(raw) <= MAX_TOTAL)
        return raw
    except (OSError, subprocess.TimeoutExpired):
        raise ToolError('TEST_DOCKER_GIT') from None


def head(root):
    """读取并校验当前 git HEAD 提交号，全零视为无效。"""
    value = _git(root, ['rev-parse', '--verify', 'HEAD']).decode('ascii').strip()
    digest(value, 40)
    require(value != '0' * 40)
    return value


def _read(root, name):
    # Open every ancestor descriptor-relative: reject directory swaps to symlinks
    # as well as leaf links/FIFOs/devices; no unbounded read of a curated file.
    path = Path(root).absolute() / name
    fd = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:-1]:
            other = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = other
        handle = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(handle, 'rb') as stream:
            before = os.fstat(stream.fileno())
            require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and before.st_size <= MAX_FILE)
            raw = stream.read(MAX_FILE + 1)
            after = os.fstat(stream.fileno())
        require(len(raw) <= MAX_FILE and (before.st_size, before.st_mtime_ns, before.st_ctime_ns) ==
                (after.st_size, after.st_mtime_ns, after.st_ctime_ns))
        return raw
    finally:
        os.close(fd)


def _walk_error(error):
    raise ToolError('TEST_DOCKER_SOURCE_IO') from None


def inputs(root):
    """遍历固定文件与源码目录，返回相对路径到字节内容的映射，并限制总量上限。"""
    root = Path(root).absolute()
    names = set(FIXED)
    for directory in DIRECTORIES:
        base = root / directory
        require(base.is_dir() and not any(p.is_symlink() for p in (base, *base.parents)))
        for current, dirs, files in os.walk(base, followlinks=False, onerror=_walk_error):
            dirs[:] = sorted(d for d in dirs if d != '__pycache__')
            require(not any((Path(current) / d).is_symlink() for d in dirs))
            names.update(name for f in files
                         if selected(name := (Path(current) / f).relative_to(root).as_posix()))
    result = {}
    size = 0
    for name in sorted(names):
        result[name] = _read(root, name)
        size += len(result[name])
        require(size <= MAX_TOTAL)
    return result


def capture(root, recipe):
    """Freeze bytes, HEAD and scoped dirty identity; double-read rejects races."""
    revision = head(root)
    files = inputs(root)
    baseline = {}
    for row in _git(root, ['ls-tree', '-r', '-z', revision, '--', *DIRECTORIES, *FIXED]).split(b'\0'):
        if not row:
            continue
        meta, raw_name = row.split(b'\t', 1)
        name = raw_name.decode('utf-8')
        if selected(name):
            mode, kind, blob = meta.decode('ascii').split()
            require(kind == 'blob' and mode in ('100644', '100755'))
            baseline[name] = blob
    changes = []
    inventory = {name: sha(data) for name, data in files.items()}
    for name in sorted(set(baseline) | set(files)):
        data = files.get(name)
        blob = None if data is None else hashlib.sha1(b'blob ' + str(len(data)).encode() + b'\0' + data).hexdigest()
        if baseline.get(name) != blob:
            changes.append([name, baseline.get(name), inventory.get(name)])
    require(head(root) == revision and inputs(root) == files)
    identity = dict(head=revision, dirty=bool(changes), dirty_sha256=sha(encoded(changes)),
                    source_sha256=sha(encoded(inventory)), build_recipe_sha256=sha(recipe))
    return files, identity, inventory


def validate(identity):
    """校验构建身份字段闭包、摘要形状与 dirty 语义，返回原对象。"""
    fields(identity, 'head dirty dirty_sha256 source_sha256 build_recipe_sha256 build_context_sha256')
    digest(identity['head'], 40)
    require(identity['head'] != '0' * 40 and type(identity['dirty']) is bool)
    for key in ('dirty_sha256', 'source_sha256', 'build_recipe_sha256', 'build_context_sha256'):
        digest(identity[key])
    require(identity['dirty'] or identity['dirty_sha256'] == sha(encoded([])))
    return identity
