"""Version 3 Docker journal: execution contract plus physical/build bindings.

The contract is an execution policy, NOT an inspect snapshot. Physical mounts,
IDs and creation timestamps live only in bindings and are re-inspected each use.
"""
import hashlib
import json
import os
import stat
from pathlib import Path

from .model import ToolError
from .test_env_policy import fields, require, text, validate_manifest, validate_cleanup_manifest, digest
from . import test_build_identity as build

# Frozen v2 compatibility value, not the current build recipe. Cleanup only.
LEGACY_RECIPE_SHA256 = 'bd7e8475d0509abc03f36c82d3fa3701a399406f1a95303db3302514fb0b6ff0'
STATE = 'docker-test-manifest.json'
CREDENTIALS = 'credentials.json'
LABEL = 'io.mathagent.test.runtime'
PROJECT = 'io.mathagent.test.project'
SLOTS = {'pg': 'container', 'redis': 'container', 'python': 'container',
         'network': 'network', 'pgdata': 'volume', 'redisdata': 'volume', 'storage': 'volume'}
MOUNTS = {'pg': [('pgdata', '/var/lib/postgresql/data')],
          'redis': [('redisdata', '/data')], 'python': [('storage', '/test-storage')]}
LEGACY_SLOTS = dict(SLOTS)
SLOTS['java'] = 'container'
MOUNTS['java'] = [('storage', '/test-storage')]


def slots(value):
    """按日志版本返回允许的资源槽位列表。"""
    return SLOTS if value['format_version'] == 4 else LEGACY_SLOTS


def pairs(items):
    """把键值对序列转成字典，重复键直接拒绝。"""
    result = {}
    for key, value in items:
        require(key not in result)
        result[key] = value
    return result


def read(fd, name):
    """在目录描述符内安全读取私有的 state/credentials JSON。"""
    require(name in (STATE, CREDENTIALS))
    require(set(os.listdir(fd)) <= {STATE, CREDENTIALS})
    try:
        handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(handle, 'rb') as stream:
            info = os.fstat(stream.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and
                    stat.S_IMODE(info.st_mode) == 0o600 and info.st_uid == os.getuid())
            raw = stream.read(65537)
        require(len(raw) <= 65536)
        return json.loads(raw, object_pairs_hook=pairs)
    except (OSError, ValueError, RecursionError):
        raise ToolError('TEST_DOCKER_PRIVATE_IO') from None


def discard_pending_writes(fd):
    """Caller MUST hold the directory lease; discard only known unpublished writes.

    A committed file is always authoritative. Never parse/promote a pending file,
    including a complete fsynced JSON payload. This is not a same-uid adversary
    boundary: all writers must cooperate with the directory lock.
    """
    try:
        known = {STATE + '.pending', CREDENTIALS + '.pending'}
        entries = set(os.listdir(fd))
        require(entries <= {STATE, CREDENTIALS} | known)
        checked = []
        for name in sorted(entries & known):
            handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            try:
                info = os.fstat(handle)
                require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and
                        stat.S_IMODE(info.st_mode) == 0o600 and info.st_uid == os.getuid() and
                        info.st_size <= 65536)
                checked.append((name, info.st_dev, info.st_ino))
            finally:
                os.close(handle)
        # Validate every leftover before deleting any; reject unexpected entries.
        for name, device, inode in checked:
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            require((info.st_dev, info.st_ino) == (device, inode))
            os.unlink(name, dir_fd=fd)
        if checked:
            os.fsync(fd)
    except (OSError, ValueError):
        raise ToolError('TEST_DOCKER_PRIVATE_IO') from None


def write(fd, name, value):
    """以 .pending 临时文件加改名的方式原子写入私有 JSON。"""
    require(name in (STATE, CREDENTIALS))
    raw = json.dumps(value, sort_keys=True).encode()
    require(len(raw) <= 65536)
    temporary = name + '.pending'
    handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    try:
        with os.fdopen(handle, 'wb') as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.rename(temporary, name, src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
    finally:
        try:
            os.unlink(temporary, dir_fd=fd)
        except FileNotFoundError:
            pass


def credential_digest(value):
    """返回凭据字典的规范化 sha256 摘要。"""
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def credentials(value, run_id, version=3):
    """校验各槽位凭据的形状、运行标识与口令唯一性。"""
    fields(value, 'python java' + (' java_app java_read' if version == 4 else ''))
    for slot, item in value.items():
        fields(item, 'run_id username password jwt_secret')
        require(item['run_id'] == run_id and item['username'] == 'test_' + slot)
        text(item['password'], r'[a-f0-9]{64}' if slot in ('java_app', 'java_read') else r'[a-f0-9]{48}')
        text(item['jwt_secret'], r'[a-f0-9]{64}')
    require(len({item['password'] for item in value.values()}) == len(value))
    return value


def validate(value, partial=False, *, cleanup=False):
    """校验 Docker 日志的版本、字段闭包与资源绑定，返回原对象。"""
    require(type(value) is dict and type(value.get('format_version')) is int)
    version = value['format_version']
    require(version in (2, 3, 4))
    fields(value, 'format_version run_id docker_host phase contract bindings active pending source_sha256'
           + (' build_identity' if version >= 3 else '') + (' java_artifact' if version == 4 else ''))
    # Old journals retain their exact identity; no execution or implicit promotion.
    require(version == 4 or partial or cleanup)
    if version == 4 and value['java_artifact'] is not None:
        fields(value['java_artifact'], 'jar_sha256 build_sha')
        digest(value['java_artifact']['jar_sha256'])
        require(value['java_artifact']['build_sha'] == value['build_identity']['head'])
    if version >= 3:
        build.validate(value['build_identity'])
        require(value['source_sha256'] == value['build_identity']['source_sha256'])
    text(value['run_id'], r'mathagent-test-[a-f0-9]{12}')
    require(type(value['docker_host']) is str and value['docker_host'].startswith('unix:///') and
            not any(c in value['docker_host'] for c in ('\n', '?', '#')))
    require(value['phase'] in ('creating', 'ready', 'destroying', 'destroyed'))
    digest(value['source_sha256'])
    if value['active'] is not None:
        text(value['active'], r'[a-f0-9]{32}')
    require(type(value['bindings']) is dict and set(value['bindings']) <= set(slots(value)))
    pending = value['pending']
    if pending is not None:
        require(type(pending) is dict and pending.get('slot') in slots(value))
        slot = pending['slot']
        if pending.get('operation') == 'create':
            fields(pending, 'operation slot name image since')
            require(value['phase'] == 'creating' and slot not in value['bindings'])
            require(pending['name'] == value['run_id'] + ('' if slot == 'network' else '-' + slot))
            text(pending['since'], r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00')
            if SLOTS[slot] == 'container':
                text(pending['image'], r'sha256:[a-f0-9]{64}')
            else:
                require(pending['image'] is None)
        else:
            fields(pending, 'operation slot')
            require(pending['operation'] == 'remove' and value['phase'] == 'destroying')
            require(slot in value['bindings'])
    if not partial:
        require(set(value['bindings']) == set(slots(value)) and value['phase'] == 'ready')
        require(pending is None)
        (validate_cleanup_manifest if cleanup else validate_manifest)(value['contract'])
        require(value['contract']['active_lease_id'] is None)
        require(value['contract']['run_id'] == value['run_id'])
        contract = value['contract']
        require(contract['databases']['host'] == 'pg' and contract['databases']['port'] == 5432)
        require(contract['databases']['allowed_users'] == ['test_python', 'test_java']
                + (['test_java_app', 'test_java_read'] if version == 4 else []))
        require(contract['redis'] == dict(resource_id='redis', db=1, prefix=value['run_id'] + ':'))
        require(contract['storage'] == dict(volume_id='storage', root='/test-storage'))
        if version >= 3:
            require(contract['format_version'] == (3 if version == 4 else 2))
            for key in ('head', 'dirty_sha256', 'build_recipe_sha256'):
                require(contract[key] == value['build_identity'][key])
        else:
            require(contract['format_version'] == 1)
            require(contract['dirty_sha256'] == value['source_sha256'])
            require(contract['head'] == '0' * 40)
            require(contract['compose_sha256'] == LEGACY_RECIPE_SHA256)
        if version == 4:
            require(value['java_artifact'] is not None)
            require(contract['targets'] == [dict(language='java',
                image_digest=value['bindings']['java']['image'],
                jar_sha256=value['java_artifact']['jar_sha256'],
                origin='http://java:18001', role='candidate', auth_bypass=False)])
        else:
            require(contract['targets'] == [dict(language='python',
                image_digest=value['bindings']['python']['image'], jar_sha256=None,
                origin='http://python:8000', role='reference', auth_bypass=False)])
        require({r['id'] for r in contract['resources']} ==
                {'pg', 'redis', 'python', 'network', 'storage'} | ({'java'} if version == 4 else set()))
        for resource in contract['resources']:
            require(resource['image_digest'] == value['bindings'][resource['id']]['image'])
            require(resource['type'] == SLOTS[resource['id']])
            require(resource['network_ids'] == (['network'] if resource['type'] == 'container' else []))
    ids = set()
    for slot, binding in value['bindings'].items():
        fields(binding, 'id kind image created mounts')
        require(binding['kind'] == SLOTS[slot])
        if binding['kind'] == 'volume':
            require(binding['id'] == value['run_id'] + '-' + slot)
        else:
            text(binding['id'], r'[a-f0-9]{64}')
        require(binding['id'] not in ids)
        ids.add(binding['id'])
        text(binding['created'], r'[0-9TZ:+.\-]{1,64}')
        if binding['kind'] == 'container':
            text(binding['image'], r'sha256:[a-f0-9]{64}')
        else:
            require(binding['image'] is None)
        require(all(volume in value['bindings'] for volume, _ in MOUNTS.get(slot, [])))
        expected_mounts = [dict(volume_id=value['bindings'][volume]['id'], destination=destination,
                               read_only=False) for volume, destination in MOUNTS.get(slot, [])]
        require(type(binding['mounts']) is list and binding['mounts'] == expected_mounts)
        for mount in binding['mounts']:
            require(type(mount['read_only']) is bool)
    return value


def assert_inspect(state, slot, item):
    """核对 docker inspect 结果与日志绑定的名称、标签、镜像及安全设置。"""
    binding = state['bindings'][slot]
    kind = binding['kind']
    require(type(item) is dict)
    require((item.get('Name') if kind == 'volume' else item.get('Id')) == binding['id'])
    labels = item.get('Config', {}).get('Labels') if kind == 'container' else item.get('Labels')
    require(type(labels) is dict and labels.get(LABEL) == state['run_id'] and
            labels.get(PROJECT) == state['run_id'])
    require(item.get('CreatedAt' if kind == 'volume' else 'Created') == binding['created'])
    if kind == 'network':
        require(item.get('Internal') is True and item.get('Driver') == 'bridge')
        expected = {b['id'] for b in state['bindings'].values() if b['kind'] == 'container'}
        require(set(item.get('Containers', {})) <= expected)
    elif kind == 'volume':
        require(item.get('Driver') == 'local' and not item.get('Options'))
    else:
        require(item.get('Image') == binding['image'])
        host = item.get('HostConfig', {})
        require(not host.get('Privileged') and not host.get('PortBindings') and not host.get('Binds'))
        require(not host.get('Devices') and not host.get('CapAdd'))
        require(host.get('PidMode', '') == '' and host.get('IpcMode') == 'private')
        require(host.get('Memory') == 2147483648 and host.get('PidsLimit') == 256)
        require(host.get('NetworkMode') == state['bindings']['network']['id'])
        require(not host.get('VolumesFrom') and not host.get('ExtraHosts'))
        require(host.get('RestartPolicy', {}).get('Name') == 'no')
        networks = item.get('NetworkSettings', {}).get('Networks', {})
        require(len(networks) == 1)
        network_ids = {n.get('NetworkID') for n in networks.values()}
        require(network_ids == {state['bindings']['network']['id']} or
                (state['phase'] in ('creating', 'destroying') and network_ids == {''} and
                 item.get('State', {}).get('Status') == 'created'))
        require(all(slot in n.get('Aliases', []) for n in networks.values()))
        mounts = item.get('Mounts', [])
        require(len(mounts) == len(MOUNTS[slot]))
        for mount, (volume, destination) in zip(sorted(mounts, key=lambda m: m['Destination']), MOUNTS[slot]):
            require(mount.get('Type') == 'volume' and mount.get('Name') == state['bindings'][volume]['id'] and
                    mount.get('Destination') == destination and mount.get('RW') is True)
        if slot in ('python', 'java'):
            require(item['Config'].get('User') == '10001:10001' and host.get('ReadonlyRootfs') is True)
            require(set(host.get('Tmpfs', {})) == {'/tmp'})
            require(host.get('CapDrop') == ['ALL'])
            require('no-new-privileges' in host.get('SecurityOpt', []))


def runtime_path(value):
    """把运行时路径规范化为绝对路径，并要求位于 PI_SCRATCH_DIR 之内。"""
    root = Path(os.environ['PI_SCRATCH_DIR'])
    path = Path(value).absolute()
    require(root.is_absolute() and root in path.parents and '..' not in path.parts)
    return path
