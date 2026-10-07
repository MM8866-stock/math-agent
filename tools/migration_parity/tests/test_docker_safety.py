"""Closed envelope and interrupted lifecycle regressions (no Docker resources)."""
import copy
from datetime import datetime, timezone
import tempfile
import unittest
from unittest.mock import Mock, patch

from tools.migration_parity import test_docker_environment as adapter
from tools.migration_parity import test_docker_state as state
from tools.migration_parity.model import ToolError
from tools.migration_parity.test_env_io import directory


def fixture():
    """构造一份合法的 v4 日志与凭据夹具。"""
    run_id = 'mathagent-test-' + 'a' * 12
    value = dict(format_version=4, run_id=run_id, docker_host='unix:///socket',
                 java_artifact=dict(build_sha='c' * 40, jar_sha256='e' * 64),
                 phase='ready', bindings={}, active=None, pending=None, source_sha256='a' * 64,
                 build_identity=dict(head='c' * 40, dirty=True, dirty_sha256='a' * 64,
                     source_sha256='a' * 64, build_recipe_sha256='b' * 64, build_context_sha256='d' * 64))
    for index, (slot, kind) in enumerate(state.SLOTS.items()):
        value['bindings'][slot] = dict(kind=kind, id=(run_id + '-' + slot if kind == 'volume' else str(index) * 64),
            image='sha256:' + 'a' * 64 if kind == 'container' else None,
            created='2026-01-01T00:00:00Z', mounts=[])
    for slot, mounts in state.MOUNTS.items():
        value['bindings'][slot]['mounts'] = [dict(volume_id=value['bindings'][volume]['id'],
            destination=destination, read_only=False) for volume, destination in mounts]
    credentials = {slot: dict(run_id=run_id, username='test_' + slot, password=letter * 48, jwt_secret=letter * 64)
                   for slot, letter in [('python', 'a'), ('java', 'b')]}
    credentials['java_read'] = dict(run_id=run_id, username='test_java_read', password='c' * 64, jwt_secret='c' * 64)
    credentials['java_app'] = dict(run_id=run_id, username='test_java_app', password='d' * 64, jwt_secret='d' * 64)
    value['contract'] = adapter._contract(value, credentials, 'backend-tests')
    return value, credentials


class SafetyTests(unittest.TestCase):
    """闭合信封与中断生命周期的无资源回归。"""
    def test_valid_closed_envelope(self):
        """合法信封通过日志与凭据校验。"""
        value, credentials = fixture()
        state.validate(value)
        state.credentials(credentials, value['run_id'], 4)

    def test_manifest_tampering(self):
        """绑定、合同与 pending 字段被篡改时一律拒绝。"""
        for path, replacement in [
            (('bindings', 'pg', 'id'), 'short'),
            (('bindings', 'pg', 'image'), 'postgres:latest'),
            (('bindings', 'storage', 'id'), 'daily-data'),
            (('bindings', 'python', 'mounts'), []),
            (('contract', 'head'), 'a' * 40),
            (('contract', 'databases', 'host'), 'daily'),
            (('contract', 'dirty_sha256'), 'b' * 64),
            (('contract', 'active_lease_id'), 'other'),
            (('pending',), {'operation': 'remove', 'slot': 'pg'}),
        ]:
            value, _ = fixture()
            target = value
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = replacement
            with self.subTest(path=path), self.assertRaises(ToolError):
                state.validate(value)

    def test_mount_bool_is_not_integer(self):
        """挂载的 read_only 必须是布尔，整数 0 不算。"""
        value, _ = fixture()
        value['bindings']['python']['mounts'][0]['read_only'] = 0
        with self.assertRaises(ToolError):
            state.validate(value)

    def test_credentials_closed_and_bound(self):
        """凭据字段闭合、与 run_id 绑定，且不接受注入式口令。"""
        value, credentials = fixture()
        for key, replacement in [('username', 'postgres'), ('run_id', 'other'),
                                 ('password', "'; DROP DATABASE daily;"), ('jwt_secret', '')]:
            bad = copy.deepcopy(credentials)
            bad['python'][key] = replacement
            with self.subTest(key=key), self.assertRaises(ToolError):
                state.credentials(bad, value['run_id'], 4)
        credentials['extra'] = {}
        with self.assertRaises(ToolError):
            state.credentials(credentials, value['run_id'], 4)

    def test_partial_destroy_does_not_depend_on_contract_expiry(self):
        """合同过期只影响完整校验，partial 清理仍可进行。"""
        value, _ = fixture()
        value['contract']['expires_at'] = '2020-01-01T00:00:00+00:00'
        with self.assertRaises(ToolError):
            state.validate(value)
        state.validate(value, partial=True)

    def test_creation_intent_survives_unknown_delivery(self):
        """投递结果未知时保留创建意图，并据此完成对账。"""
        value, _ = fixture()
        value.update(phase='creating', bindings={}, contract=None)
        docker = Mock()
        docker.call.side_effect = ToolError('TEST_DOCKER_DELIVERY_UNKNOWN')
        with tempfile.TemporaryDirectory() as tmp, directory(tmp) as fd:
            with self.assertRaises(ToolError):
                adapter._create_object(docker, value, fd, 'network', ['network', 'create'])
            saved = state.validate(state.read(fd, state.STATE), partial=True)
            self.assertEqual(saved['pending']['slot'], 'network')
            docker.ids.return_value = set()
            adapter._resolve_pending(docker, saved, fd)
            self.assertIsNone(saved['pending'])
            self.assertEqual(saved['bindings'], {})

    def test_creation_record_rejects_foreign_or_old_object(self):
        """登记创建结果时拒绝外来或过旧的对象。"""
        value, _ = fixture()
        value.update(phase='creating', bindings={}, contract=None)
        value['pending'] = dict(operation='create', slot='network', name=value['run_id'],
                                image=None, since=datetime.now(timezone.utc).isoformat())
        item = dict(Name=value['run_id'], Id='a' * 64, Created='2020-01-01T00:00:00Z',
                    Labels={state.LABEL: value['run_id'], state.PROJECT: value['run_id']})
        with tempfile.TemporaryDirectory() as tmp, directory(tmp) as fd:
            with self.assertRaises(ToolError):
                adapter._record(Mock(inspect=Mock(return_value=item)), value, fd, 'network', item['Id'])
        self.assertEqual(value['bindings'], {})

    def test_interrupted_removal_requires_successful_full_inventory(self):
        """删除中断后必须先拿到完整清单才能移除绑定。"""
        value, _ = fixture()
        value.update(phase='destroying', pending=dict(operation='remove', slot='python'))
        with tempfile.TemporaryDirectory() as tmp, directory(tmp) as fd:
            docker = Mock()
            docker.ids.side_effect = ToolError('unavailable')
            with self.assertRaises(ToolError):
                adapter._resolve_pending(docker, value, fd)
            self.assertIn('python', value['bindings'])
            docker.ids.side_effect = None
            docker.ids.return_value = set()
            adapter._resolve_pending(docker, value, fd)
            self.assertNotIn('python', value['bindings'])
            self.assertIsNone(value['pending'])

    def test_failure_fences_before_clearing_active(self):
        """失败时先围栏；围栏失败则保留 active。"""
        value, credentials = fixture()
        with tempfile.TemporaryDirectory() as tmp, directory(tmp) as fd:
            state.write(fd, state.STATE, value)
            state.write(fd, state.CREDENTIALS, credentials)
            with patch.object(state, 'runtime_path', return_value=tmp), patch.object(adapter, 'Docker'), \
                 patch.object(adapter, '_worker', side_effect=ToolError('failure')), \
                 patch.object(adapter, '_quiesce') as fence:
                with self.assertRaises(ToolError):
                    adapter.run(tmp, 'python-lint', ['ruff', 'check', 'app/'])
                fence.assert_called_once()
                self.assertIsNone(state.read(fd, state.STATE)['active'])
                fence.side_effect = ToolError('cannot fence')
                with self.assertRaises(ToolError):
                    adapter.run(tmp, 'python-lint', ['ruff', 'check', 'app/'])
                self.assertIsNotNone(state.read(fd, state.STATE)['active'])

    def test_container_inspect_closed_security(self):
        """容器 inspect 的权限、挂载、端口与安全项必须闭合。"""
        value, _ = fixture()
        binding = value['bindings']['python']
        item = dict(Id=binding['id'], Image=binding['image'], Created=binding['created'],
            Config=dict(User='10001:10001', Labels={state.LABEL:value['run_id'], state.PROJECT:value['run_id']}),
            HostConfig=dict(Privileged=False, PortBindings={}, Binds=None, Devices=[], CapAdd=None,
                PidMode='', IpcMode='private', Memory=2147483648, PidsLimit=256,
                NetworkMode=value['bindings']['network']['id'], RestartPolicy={'Name':'no'},
                ReadonlyRootfs=True, Tmpfs={'/tmp':'rw'}, CapDrop=['ALL'], SecurityOpt=['no-new-privileges']),
            NetworkSettings={'Networks':{'owned':{'NetworkID':value['bindings']['network']['id'], 'Aliases':['python']}}},
            Mounts=[dict(Type='volume', Name=value['bindings']['storage']['id'], Destination='/test-storage', RW=True)])
        state.assert_inspect(value, 'python', item)
        for key, replacement in [('Privileged',True), ('Binds',['/host:/host']),
                                 ('PortBindings',{'8000/tcp':[{'HostPort':'8000'}]}), ('Devices',['host']),
                                 ('CapAdd',['SYS_ADMIN']), ('ReadonlyRootfs',False), ('CapDrop',[]),
                                 ('Tmpfs',{'/tmp':'rw','/other':'rw'}), ('NetworkMode','host'),
                                 ('Memory',0), ('PidsLimit',0), ('SecurityOpt',[])]:
            bad = copy.deepcopy(item)
            bad['HostConfig'][key] = replacement
            with self.subTest(key=key), self.assertRaises(ToolError):
                state.assert_inspect(value,'python',bad)
        for key, replacement in [('Mounts',[]), ('Mounts',item['Mounts']*2),
                                 ('Image','sha256:'+'f'*64), ('Created','2020-01-01T00:00:00Z')]:
            bad = copy.deepcopy(item)
            bad[key] = replacement
            with self.subTest(key=key), self.assertRaises(ToolError):
                state.assert_inspect(value,'python',bad)

    def test_unknown_private_file_refused(self):
        """私有目录出现未知文件时拒绝读取。"""
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp, directory(tmp) as fd:
            state.write(fd,state.STATE,{'ok':True})
            Path(tmp,'unexpected').touch()
            with self.assertRaises(ToolError):
                state.read(fd,state.STATE)

    def test_help_and_unknown_options_are_not_execution(self):
        """help 与未登记选项不构成执行，也不接触 Docker。"""
        import io
        from contextlib import redirect_stderr
        with patch.object(adapter,'Docker') as docker:
            for args in (['--help'], ['create','--runtime','SECRET','--help'],
                         ['run','--runtime','SECRET','--','python-test','--collect-only']):
                output=io.StringIO()
                with redirect_stderr(output):
                    self.assertEqual(adapter.main(args),2)
                self.assertEqual(output.getvalue(),'TEST_DOCKER_REFUSED\n')
            docker.assert_not_called()

    def test_destroy_requires_fresh_readback_before_any_removal(self):
        """销毁前必须先做一次新鲜读回，失败则不做任何删除。"""
        value, credentials = fixture()
        with tempfile.TemporaryDirectory() as tmp, directory(tmp) as fd:
            state.write(fd, state.STATE, value)
            state.write(fd, state.CREDENTIALS, credentials)
            with patch.object(state, 'runtime_path', return_value=tmp), patch.object(adapter, 'Docker') as docker, \
                 patch.object(adapter, '_worker', side_effect=ToolError('identity mismatch')), \
                 patch.object(adapter, '_quiesce') as fence:
                with self.assertRaises(ToolError):
                    adapter.destroy(tmp)
                fence.assert_called_once()
                docker.return_value.call.assert_not_called()
                saved = state.read(fd, state.STATE)
                self.assertEqual(saved['phase'], 'ready')
                self.assertIsNone(saved['active'])
