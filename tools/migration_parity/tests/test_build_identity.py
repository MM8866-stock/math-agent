"""Frozen curated bytes, scoped dirty identity, and versioned journal refusal."""
import copy
import hashlib
import io
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

from tools.migration_parity import test_build_identity as build
from tools.migration_parity import test_docker_image as image
from tools.migration_parity import test_docker_environment as adapter
from tools.migration_parity import test_docker_state as state
from tools.migration_parity.test_docker_worker import verify_build
from tools.migration_parity.test_env_io import directory
from tools.migration_parity.model import ToolError
from tools.migration_parity.tests.test_docker_safety import fixture


class BuildTests(unittest.TestCase):
    """冻结的构建字节、受限 dirty 身份与版本化日志拒绝的回归。"""
    def setUp(self):
        """在临时目录搭出受控源码树并伪造 git 输出。"""
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for name in build.DIRECTORIES:
            (self.root / name).mkdir(parents=True, exist_ok=True)
        for name in (*build.FIXED, 'backend/app/example.py'):
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_bytes(b'pass\n')
        self.files = build.inputs(self.root)
        self.tree = b''.join(b'100644 blob ' + hashlib.sha1(b'blob ' + str(len(data)).encode() + b'\0' + data)
                            .hexdigest().encode() + b'\t' + name.encode() + b'\0'
                            for name, data in self.files.items())
        self.git = patch.object(build, '_git', side_effect=lambda root, args:
                                b'c' * 40 + b'\n' if args[0] == 'rev-parse' else self.tree)
        self.git.start()
        self.addCleanup(self.git.stop)

    def test_clean_snapshot_exact_curated_tar(self):
        """干净快照生成精确的精选 tar，且两次结果一致。"""
        raw, identity = image.image_context(self.root)
        self.assertFalse(identity['dirty'])
        self.assertEqual(identity['head'], 'c' * 40)
        self.assertEqual(identity['build_context_sha256'], build.sha(raw))
        with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
            self.assertEqual(set(archive.getnames()), set(self.files) | {'Dockerfile', 'test-build-identity.json'})
            for name, data in self.files.items():
                self.assertEqual(archive.extractfile(name).read(), data)
        self.assertEqual(image.image_context(self.root), (raw, identity))

    def test_dirty_modified_added_deleted_changes_digest(self):
        """修改、新增、删除源码都会改变 dirty 与源摘要。"""
        _, before = image.image_context(self.root)
        for action in ('modify', 'add', 'delete'):
            path = self.root / 'backend/app/example.py'
            if action == 'modify':
                path.write_bytes(b'changed\n')
            elif action == 'add':
                (self.root / 'backend/app/new.py').write_bytes(b'new\n')
            else:
                path.unlink()
            _, after = image.image_context(self.root)
            self.assertTrue(after['dirty'])
            self.assertNotEqual(before['dirty_sha256'], after['dirty_sha256'])
            self.assertNotEqual(before['source_sha256'], after['source_sha256'])
            before = after

    def test_excluded_files_are_never_read_or_hashed(self):
        """被排除的文件（含 .env）从不被读取或摘要。"""
        _, before = image.image_context(self.root)
        # Scratch fixtures only: no daily dotenv is touched.
        for name in ('.env', 'backend/.env', 'backend/app/secret.txt', 'frontend-secret.py'):
            (self.root / name).symlink_to('/does-not-exist/SECRET')
        self.assertEqual(image.image_context(self.root)[1], before)

    def test_symlink_leaf_and_directory_refused(self):
        """符号链接的叶子文件与目录都被拒绝。"""
        path = self.root / 'backend/app/example.py'
        path.unlink()
        path.symlink_to('/does-not-exist/SECRET')
        with self.assertRaises((ToolError, OSError)):
            image.image_context(self.root)
        path.unlink()
        (self.root / 'backend/app/nested').symlink_to(self.root / 'backend/tests', target_is_directory=True)
        with self.assertRaises(ToolError):
            image.image_context(self.root)

    def test_fifo_and_oversized_file_refused(self):
        """FIFO 与超限文件被拒绝。"""
        path = self.root / 'backend/app/example.py'
        path.unlink()
        os.mkfifo(path)
        with self.assertRaises(ToolError):
            image.image_context(self.root)
        path.unlink()
        path.write_bytes(b'x' * (build.MAX_FILE + 1))
        with self.assertRaises(ToolError):
            image.image_context(self.root)

    def test_head_changes_during_capture_refused(self):
        """采集期间 HEAD 变化即拒绝。"""
        with patch.object(build, 'head', side_effect=['a' * 40, 'b' * 40]), self.assertRaises(ToolError):
            image.image_context(self.root)

    def test_source_changes_during_capture_refused(self):
        """采集期间源码输入变化即拒绝。"""
        with patch.object(build, 'inputs', side_effect=[self.files, {}]), self.assertRaises(ToolError):
            image.image_context(self.root)

    def test_build_change_prevents_any_resource_creation(self):
        """构建期间源码变化时，不创建任何资源。"""
        raw, identity = image.image_context(self.root)
        target = self.root / 'runtime'
        daemon = Mock(host='unix:///socket')
        def change(*args, **kwargs):
            (self.root / 'backend/app/example.py').write_bytes(b'changed during build')
            return 'image'
        daemon.call.side_effect = change
        with patch.object(adapter, 'ROOT', self.root), patch.object(adapter, 'Docker', return_value=daemon), \
                patch.object(state, 'runtime_path', return_value=target), self.assertRaises(ToolError):
            adapter.create(target, 'backend-tests')
        self.assertEqual(daemon.call.call_count, 1)
        self.assertEqual(daemon.call.call_args.args[1], raw)
        with directory(target) as fd:
            saved = state.validate(state.read(fd, state.STATE), partial=True)
        self.assertEqual(saved['bindings'], {})
        self.assertEqual(saved['build_identity'], identity)

    def test_image_bytes_read_back_not_only_claims(self):
        """镜像内字节读回必须与身份一致，篡改即拒绝。"""
        raw, identity = image.image_context(self.root)
        with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
            for name in ('Dockerfile', 'test-build-identity.json'):
                (self.root / name).write_bytes(archive.extractfile(name).read())
        request = {'build_identity': identity, 'manifest': dict(format_version=2,
            **{k: identity[k] for k in ('head', 'dirty_sha256', 'build_recipe_sha256')})}
        self.assertEqual(verify_build(request, self.root)['head'], identity['head'])
        bad = copy.deepcopy(request)
        bad['build_identity']['build_context_sha256'] = 'f' * 64
        with self.assertRaises(ToolError):
            verify_build(bad, self.root)
        (self.root / 'backend/app/example.py').write_bytes(b'tampered')
        with self.assertRaises(ToolError):
            verify_build(request, self.root)

    def test_unreadable_tree_is_not_silently_omitted(self):
        """遍历失败不静默跳过，而是拒绝。"""
        def inaccessible(*args, **kwargs):
            kwargs['onerror'](PermissionError('SECRET'))
        with patch.object(build.os, 'walk', side_effect=inaccessible), self.assertRaises(ToolError):
            image.image_context(self.root)

    def test_zero_head_invalid_boolean_and_extra_identity_refused(self):
        """全零 HEAD、非布尔 dirty 与多余字段都被拒绝。"""
        _, identity = image.image_context(self.root)
        for key, value in [('head', '0' * 40), ('dirty', 1), ('extra', 'SECRET'),
                           ('build_context_sha256', None)]:
            with self.subTest(key=key), self.assertRaises(ToolError):
                build.validate(dict(identity, **{key: value}))

    def test_recipe_or_head_change_is_detected(self):
        """配方或 HEAD 变化会被 verify_unchanged 检出。"""
        _, identity = image.image_context(self.root)
        with patch.object(build, 'head', return_value='b' * 40), self.assertRaises(ToolError):
            image.verify_unchanged(self.root, identity)
        (self.root / 'backend-java/Dockerfile').write_bytes(b'changed')
        with self.assertRaises(ToolError):
            image.verify_unchanged(self.root, identity)
 
    def test_java_inputs_and_nonzero_reproducible_resource_timestamps(self):
        """Java 源码与白名单资源进入上下文，mtime 固定为非零可复现值。"""
        java = self.root / 'backend-java/src/main/java/Example.java'
        java.parent.mkdir(parents=True)
        java.write_text('class Example {}')
        resource = self.root / build.JAVA_RESOURCES[1]
        resource.parent.mkdir(parents=True)
        resource.write_text('{}')
        excluded = resource.parent / 'secret.json'
        excluded.write_text('excluded')
        raw, identity = image.image_context(self.root)
        with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
            self.assertIn(java.relative_to(self.root).as_posix(), archive.getnames())
            self.assertIn(resource.relative_to(self.root).as_posix(), archive.getnames())
            self.assertNotIn(excluded.relative_to(self.root).as_posix(), archive.getnames())
            self.assertTrue(all(item.mtime == 1 for item in archive.getmembers()))
        java.write_text('class Changed {}')
        with self.assertRaises(ToolError):
            image.verify_unchanged(self.root, identity)


class VersionTests(unittest.TestCase):
    """版本化日志只做清理、不接受旧字段的回归。"""
    def test_new_contract_rejects_compose_alias_and_zero_head(self):
        """新合同拒绝 compose 别名与全零 HEAD。"""
        value, _ = fixture()
        for key, replacement in [('compose_sha256', 'a' * 64), ('head', '0' * 40)]:
            bad = copy.deepcopy(value)
            bad['contract'][key] = replacement
            with self.assertRaises(ToolError):
                state.validate(bad)

    def test_old_journal_cleanup_only_no_upgrade(self):
        """旧日志只允许清理，不做升级或字段提升。"""
        value, _ = fixture()
        value['format_version'] = 2
        del value['build_identity']
        del value['java_artifact']
        del value['bindings']['java']
        contract = value['contract']
        del contract['execution']
        contract['resources'] = [r for r in contract['resources'] if r['id'] != 'java']
        contract['databases']['allowed_users'] = ['test_python', 'test_java']
        contract['targets'] = [dict(language='python', image_digest=value['bindings']['python']['image'],
                                    jar_sha256=None, origin='http://python:8000', role='reference', auth_bypass=False)]
        contract['format_version'] = 1
        contract['head'] = '0' * 40
        del contract['build_recipe_sha256']
        contract['compose_sha256'] = state.LEGACY_RECIPE_SHA256
        with self.assertRaises(ToolError):
            state.validate(value)
        state.validate(value, cleanup=True)
        state.validate(value, partial=True)
        self.assertEqual(value['format_version'], 2)

    def test_versions_never_accept_each_others_fields(self):
        """v3 与 v4 日志互不接受对方的字段。"""
        value, _ = fixture()
        for bad in (dict(value, format_version=2), dict(value, format_version=True), value['contract']):
            with self.assertRaises(ToolError):
                state.validate(bad, partial=True)
