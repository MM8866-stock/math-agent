"""No-resource negative tests for the explicit Docker adapter."""
import copy
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest.mock import patch

from tools.migration_parity import test_docker_environment as adapter
from tools.migration_parity import test_docker_state as state
from tools.migration_parity.test_env_io import directory, lease
from tools.migration_parity.model import ToolError


class DockerTests(unittest.TestCase):
    """显式 Docker 适配器的无资源负向回归。"""
    def test_daemon_must_be_explicit(self):
        """未显式给出合法 unix DOCKER_HOST 时拒绝构造适配器。"""
        for values in ({}, {'DOCKER_HOST': 'tcp://localhost:2375'},
                       {'DOCKER_HOST': 'unix:///socket', 'DOCKER_CONTEXT': 'default'}):
            with patch.dict(os.environ, values, clear=True), self.assertRaises(ToolError):
                adapter.Docker()

    def test_daemon_cannot_change(self):
        """运行期不允许切换 Docker 端点。"""
        with patch.dict(os.environ, {'DOCKER_HOST': 'unix:///new', 'DOCKER_CONTEXT': ''}):
            with self.assertRaises(ToolError):
                adapter.Docker('unix:///old')

    def test_profile_and_command_rejections_do_not_call_docker(self):
        """非法 profile 或命令在调用 docker 之前就被拒绝。"""
        with patch.object(adapter.subprocess, 'run') as call:
            for runner, args in [('java-test', ['-Ppostgres-it', '-Dit.test=PaperMappingIT', 'verify']),
                                 ('shell', ['-c', 'SECRET']), ('python-test', ['--help']),
                                 ('python-alembic', ['downgrade', 'base'])]:
                with self.assertRaises(ToolError):
                    adapter.run('/SECRET', runner, args)
            with self.assertRaises(ToolError):
                adapter.create('/SECRET', 's1-05')
            call.assert_not_called()

    def test_cli_error_does_not_disclose_input(self):
        """CLI 参数错误只输出固定代码，不回显输入。"""
        output = io.StringIO()
        with redirect_stderr(output):
            self.assertEqual(adapter.main(['SECRET']), 2)
        self.assertEqual(output.getvalue(), 'TEST_DOCKER_REFUSED\n')

    def test_private_io_bounds_duplicates_symlinks(self):
        """私有 IO 拒绝重复键、超长、非 UTF-8 与符号链接。"""
        with tempfile.TemporaryDirectory() as tmp, directory(tmp) as fd:
            state.write(fd, state.STATE, {'ok': 1})
            self.assertEqual(state.read(fd, state.STATE), {'ok': 1})
            target = Path(tmp) / state.STATE
            for raw in (b'{"x":1,"x":1}', b'x' * 65537, b'\xff'):
                target.write_bytes(raw)
                with self.assertRaises(ToolError):
                    state.read(fd, state.STATE)
            target.unlink()
            target.symlink_to('/SECRET')
            with self.assertRaises(ToolError):
                state.read(fd, state.STATE)

    def test_manifest_closed_shape(self):
        """清单字段必须闭合，布尔不算整数版本号。"""
        for value in ({}, {'format_version': True}):
            with self.assertRaises(ToolError):
                state.validate(value)

    def test_volume_labels_driver_identity_and_birth_time(self):
        """卷的名称、标签、驱动、创建时间与选项必须与绑定一致。"""
        fixture = dict(run_id='mathagent-test-' + 'a'*12,
                       bindings={'storage': dict(id='owned', kind='volume', image=None, created='2026-01-01T00:00:00Z')})
        item = dict(Name='owned', CreatedAt='2026-01-01T00:00:00Z', Driver='local', Options=None,
                    Labels={state.LABEL: fixture['run_id'], state.PROJECT: fixture['run_id']})
        state.assert_inspect(fixture, 'storage', item)
        for key, value in [('Name', 'foreign'), ('CreatedAt', '2026-02-01T00:00:00Z'),
                           ('Driver', 'nfs'), ('Options', {'device': '/host'}), ('Labels', {})]:
            bad = copy.deepcopy(item)
            bad[key] = value
            with self.assertRaises(ToolError):
                state.assert_inspect(fixture, 'storage', bad)

    def test_directory_lock_is_shared_with_core(self):
        """目录租约与核心 runtime 锁共用同一把 flock。"""
        with tempfile.TemporaryDirectory() as tmp, directory(tmp) as fd, lease(fd):
            with directory(tmp) as other, self.assertRaises(ToolError), lease(other):
                pass

    def test_credential_digest_changes(self):
        """凭据内容变化会改变摘要。"""
        self.assertNotEqual(state.credential_digest({'p': 'a'}), state.credential_digest({'p': 'b'}))

    def test_extra_inventory_refused(self):
        """清单包含未登记的资源项时拒绝。"""
        docker = object.__new__(adapter.Docker)
        fixture = {'run_id': 'owned', 'bindings': {}}
        with patch.object(docker, 'call', return_value='extra'), self.assertRaises(ToolError):
            docker.inventory(fixture)

    def test_json_duplicate_rejection(self):
        """清单 JSON 出现重复键时拒绝解析。"""
        with self.assertRaises(ToolError):
            json.loads('{"secret":1,"secret":2}', object_pairs_hook=state.pairs)
