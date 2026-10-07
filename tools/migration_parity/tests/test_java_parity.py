"""Java parity seam: no daemon, no application dependencies."""
import copy
import json
import unittest
from unittest.mock import patch

from tools.migration_parity import evidence, environment
from tools.migration_parity.model import ToolError
import tempfile
from pathlib import Path
from tools.migration_parity.tests.support import environment_ticket


class JavaParityTests(unittest.TestCase):
    """Java 对齐缝隙的回归：不接触 daemon 与应用依赖。"""
    def test_identity_rejects_unobserved_build_role_and_source(self):
        """构建版本、JAR、角色、语言或绕过开关不符即拒绝身份。"""
        from tools.migration_parity.java_environment import validate_identity
        expected = dict(language='java', build_sha='a' * 40, jar_sha256='b' * 64,
                        schema_head='0036_question_figure_role', role='candidate', auth_bypass=False)
        self.assertEqual(validate_identity(expected, 'a' * 40, 'b' * 64,
                                           '0036_question_figure_role'), expected)
        for key, value in [('build_sha', 'c' * 40), ('jar_sha256', 'c' * 64),
                           ('role', 'python'), ('language', 'python'), ('auth_bypass', True),
                           ('schema_head', 'unknown')]:
            with self.subTest(key=key), self.assertRaises(ToolError):
                validate_identity(dict(expected, **{key: value}), 'a' * 40, 'b' * 64,
                                  '0036_question_figure_role')

    def test_wrong_restore_target_refuses_before_reset(self):
        """目标不是 java 时，在重置之前就拒绝准备。"""
        with patch.object(environment, '_verify', side_effect=AssertionError('docker')):
            with self.assertRaises(ToolError):
                environment._prepare(None, {'target': 'java', 'schema_version': 2},
                                     'python', None, 'A-health-001')

    def test_java_ticket_requires_physical_artifact_fields(self):
        """java 票据必须带 jar_sha256 与 source_sha256，且形状合法。"""
        with tempfile.TemporaryDirectory() as directory:
            path, _ = environment_ticket(Path(directory))
            ticket = evidence.read_document(path)
        ticket['target'] = 'java'
        ticket['roles']['api'] = 'java'
        ticket['build']['kind'] = 'java-api'
        with self.assertRaises(ToolError):
            evidence._ticket(ticket)
        ticket['build'].update(jar_sha256='b' * 64, source_sha256='c' * 64)
        self.assertEqual(evidence._ticket(ticket), ticket)
        for key in ('jar_sha256', 'source_sha256'):
            broken = copy.deepcopy(ticket)
            broken['build'][key] = 'unknown'
            with self.assertRaises(ToolError):
                evidence._ticket(broken)

    def test_explicit_java_init_is_separate_and_private(self):
        """java init 独立且私有：env/compose 都是 0600，且不可重复初始化。"""
        import os
        from tools.migration_parity import java_environment as java
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                'PI_SCRATCH_DIR': directory, 'DOCKER_HOST': 'unix:///tmp/parity-test.sock',
                'DOCKER_CONTEXT': ''}):
            runtime = Path(directory) / 'run'
            java.init(runtime)
            state = environment._state(runtime)
            self.assertEqual(state['target'], 'java')
            self.assertEqual(state['schema_version'], 2)
            self.assertEqual((runtime / 'runtime.env').stat().st_mode & 0o777, 0o600)
            self.assertEqual((runtime / 'compose.yml').stat().st_mode & 0o777, 0o600)
            self.assertNotIn('password', str(state).lower())
            with self.assertRaises(ToolError):
                java.init(runtime)
            with patch.object(environment, '_docker', side_effect=AssertionError('docker')):
                with self.assertRaises(ToolError):
                    environment._prepare(runtime, state, 'python', None, 'A-health-001')

    def test_unknown_and_modified_cases_never_reset(self):
        """未登记或被改动的用例永不触发重置。"""
        from tools.migration_parity import java_environment as java
        with patch.object(java, 'ensure_inactive'), patch.object(environment, '_verify',
                side_effect=AssertionError('docker')):
            for case_id in ('B-paper-edit-001', 'A-paper-pdf-001'):
                with self.subTest(case=case_id), self.assertRaises(ToolError):
                    java.prepare(None, {}, environment.ROOT / 'tools/migration_parity/requests/python-smoke.json', case_id)

    def test_wrong_claim_origin_target_roles_rejected_before_docker(self):
        """claim 的 origin/target/roles 不符时在碰 Docker 之前拒绝。"""
        from tools.migration_parity import java_environment as java
        with tempfile.TemporaryDirectory() as directory:
            path, _ = environment_ticket(Path(directory))
            ticket = evidence.read_document(path)
        state = dict(revision='a' * 40, image_id='sha256:' + 'b' * 64,
                     jar_sha256='c' * 64, source_sha256='d' * 64, environment_id='unit-env')
        state['compose_sha256'] = java.source.sha(java.COMPOSE.read_bytes())
        ticket.update(target='java', origin=java.ORIGIN, roles=java.ROLES, build=java.ticket_build(state))
        with patch.object(environment, '_image', side_effect=AssertionError('docker')):
            for change in (dict(origin='http://127.0.0.1:8000'), dict(target='python'),
                           dict(roles=dict(api='java', worker='python', beat=None))):
                with self.subTest(change=change), self.assertRaises(ToolError):
                    java.verify_claim(path, state, dict(ticket, **change))

    def test_active_java_case_blocks_prepare_before_case_or_docker(self):
        """已有 active 用例时，在取用例或碰 Docker 之前就拒绝 prepare。"""
        from tools.migration_parity import java_environment as java
        with patch.object(java, 'ensure_inactive', side_effect=ToolError('CASE_ACTIVE')):
            with self.assertRaisesRegex(ToolError, 'CASE_ACTIVE'):
                java.prepare(None, {}, None, 'A-health-001')

    def test_unknown_identity_fields_and_numeric_bypass_are_rejected(self):
        """身份字段必须闭合，数字 0 不能冒充 False。"""
        from tools.migration_parity.java_environment import validate_identity
        value = dict(language='java', build_sha='a' * 40, jar_sha256='b' * 64,
                     schema_head='head', role='candidate', auth_bypass=False)
        for changed in (dict(value, extra='unknown'), dict(value, auth_bypass=0)):
            with self.assertRaises(ToolError):
                validate_identity(changed, 'a' * 40, 'b' * 64, 'head')

    def test_observed_head_accepts_singular_and_single_list(self):
        """读回的库头接受单数字段或单元素列表，其余形状拒绝。"""
        from tools.migration_parity.java_environment import _observed_head
        self.assertEqual(_observed_head({'schema_head': '0036_question_figure_role'}),
                         '0036_question_figure_role')
        self.assertEqual(_observed_head({'schema_heads': ['0036_question_figure_role']}),
                         '0036_question_figure_role')
        for broken in ({}, {'schema_heads': []}, {'schema_heads': ['a', 'b']}, {'schema_heads': 'head'}):
            with self.subTest(broken=broken), self.assertRaises(ToolError):
                _observed_head(broken)


def _mount(volume, destination, writable):
    return {'Type': 'volume', 'Name': 'vol-' + volume, 'Destination': destination, 'RW': writable}


def _container(resources, service):
    return next(r for r in resources if r['kind'] == 'container'
                and r['labels']['com.docker.compose.service'] == service)


def _set_env(resources, service, key, value):
    rows = _container(resources, service)['detail']['Config']['Env']
    rows[:] = [row for row in rows if not row.startswith(key + '=')]
    rows.append(key + '=' + value)


class JavaRpcServiceFenceTests(unittest.TestCase):
    """只读 RPC 服务资源围栏：精确接受，多/少/改名/越权逐项拒绝。"""

    IMAGE = 'sha256:' + 'e' * 64
    PINNED = 'sha256:' + 'd' * 64
    READ_PASSWORD = 'a' * 64
    APP_PASSWORD = 'c' * 64
    DB_PASSWORD = 'f' * 64
    SECRET = 'b' * 64
    FERNET_KEY = 'g' * 43 + '='
    CMD = ['java', '-jar', '/workspace/backend-java/target/backend-java-0.1.0-SNAPSHOT.jar',
           '--server.address=0.0.0.0', '--server.port=18001', '--isolated.identity.enabled=true']

    def setUp(self):
        """准备私有 runtime.env、state 与 compose 资源清单。"""
        self.runtime = tempfile.TemporaryDirectory()
        self.addCleanup(self.runtime.cleanup)
        self.env_file = Path(self.runtime.name) / 'runtime.env'
        self.credentials = {'PARITY_PROJECT': 'mathagent-parity-' + '0' * 12, 'PARITY_ENV_ID': '1' * 24,
                            'PARITY_IMAGE': 'mathagent-parity-java:' + '1' * 24, 'PARITY_DB_PASSWORD': self.DB_PASSWORD,
                            'PARITY_READ_PASSWORD': self.READ_PASSWORD, 'PARITY_APP_PASSWORD': self.APP_PASSWORD,
                            'PARITY_JWT_SECRET': self.SECRET, 'PARITY_FERNET_KEY': self.FERNET_KEY}
        self.write_env(self.credentials)
        self.state = {'image_id': self.IMAGE, 'env_file': str(self.env_file)}
        self.resources = self._resources()

    def write_env(self, credentials):
        """按给定键值重写私有 runtime.env（含越界/缺项用例）。"""
        self.env_file.write_text(''.join(f'{key}={value}\n' for key, value in credentials.items()))

    def _resources(self):
        base = {'com.docker.compose.project': 'unit-project',
                'io.mathagent.parity.environment': 'unit-env'}
        networks = {
            'default': {'kind': 'network', 'id': 'net-default', 'detail': {'Internal': True, 'Containers': {}},
                        'labels': dict(base, **{'com.docker.compose.network': 'default'})},
            'edge': {'kind': 'network', 'id': 'net-edge', 'detail': {'Internal': False, 'Containers': {}},
                     'labels': dict(base, **{'com.docker.compose.network': 'edge'})},
        }
        volumes = {name: {'kind': 'volume', 'id': 'vol-' + name, 'detail': {},
                          'labels': dict(base, **{'com.docker.compose.volume': name})}
                   for name in ('db_data', 'redis_data', 'storage_data')}
        authority = 'parity_java_read:' + self.READ_PASSWORD + '@db:5432/questionbank_parity'
        specs = {
            'api': dict(image=self.IMAGE, networks=('default', 'edge'), cmd=self.CMD,
                        ports={'18001/tcp': [{'HostIp': '127.0.0.1', 'HostPort': '18001'}], '18002/tcp': None},
                        mounts=[_mount('storage_data', '/workspace/backend/storage', False)],
                        env=['JAVA_DATABASE_URL=jdbc:postgresql://db:5432/questionbank_parity',
                             'JAVA_DATABASE_USER=parity_java_app',
                             'JAVA_DATABASE_PASSWORD=' + self.APP_PASSWORD,
                             'PARITY_READ_PASSWORD=' + self.READ_PASSWORD,
                             'JWT_SECRET=' + self.SECRET,
                             'PYTHONPATH=/workspace:/workspace/backend',
                             'PYTHON_RPC_TARGET=python-rpc:18002',
                             'MODEL_SECRET_ENCRYPTION_KEY=' + self.FERNET_KEY]),
            'db': dict(image=self.PINNED, networks=('default',), ports={}, cmd=[], env=[],
                       mounts=[_mount('db_data', '/var/lib/postgresql/data', True)]),
            'redis': dict(image=self.PINNED, networks=('default',), ports={}, cmd=[], env=[],
                          mounts=[_mount('redis_data', '/data', True)]),
            'python-rpc': dict(image=self.IMAGE, networks=('default',), ports={}, mounts=[],
                               cmd=['python', '-m', 'tools.migration_parity.rpc_service'],
                               env=['ENV=development', 'AUTH_BYPASS_FOR_TEST=0', 'JWT_ALGORITHM=HS256',
                                    'JWT_SECRET=' + self.SECRET,
                                    'DATABASE_URL_ASYNC=postgresql+asyncpg://' + authority,
                                    'DATABASE_URL_SYNC=postgresql+psycopg2://' + authority,
                                    'PYTHONPATH=/workspace:/workspace/backend']),
        }
        containers = []
        for service, spec in specs.items():
            ident = 'container-' + service
            containers.append({
                'kind': 'container', 'id': ident,
                'labels': dict(base, **{'com.docker.compose.service': service}),
                'detail': {'Image': spec['image'],
                           'State': {'Health': {'Status': 'healthy'}, 'Running': True},
                           'NetworkSettings': {
                               'Networks': {name: {'NetworkID': networks[name]['id']} for name in spec['networks']},
                               'Ports': spec['ports']},
                           'Mounts': spec['mounts'],
                           'HostConfig': {'Privileged': False, 'PidMode': ''},
                           'Config': {'Cmd': spec['cmd'], 'Env': spec['env']}}})
            networks['default']['detail']['Containers'][ident] = {}
            if service == 'api':
                networks['edge']['detail']['Containers'][ident] = {}
        return [*networks.values(), *volumes.values(), *containers]

    def _check(self, mutate=None):
        from tools.migration_parity import java_environment as java
        resources = copy.deepcopy(self.resources)
        if mutate is not None:
            mutate(resources)
        with patch.object(environment, '_docker', return_value=json.dumps([{'Id': self.PINNED}])):
            return java.api(self.state, resources)

    def test_exact_resource_set_is_accepted(self):
        """资源集合精确匹配时返回 api 容器 id。"""
        self.assertEqual(self._check(), 'container-api')

    def test_api_uses_the_lock_capable_application_role(self):
        """api 用应用角色加它自己的口令；换只读角色、换口令或换读回凭据都拒绝。"""
        def read_role(resources):
            _set_env(resources, 'api', 'JAVA_DATABASE_USER', 'parity_java_read')

        def read_password(resources):
            _set_env(resources, 'api', 'JAVA_DATABASE_PASSWORD', self.READ_PASSWORD)

        def foreign_application_password(resources):
            _set_env(resources, 'api', 'JAVA_DATABASE_PASSWORD', 'z' * 64)

        def missing_read_credential(resources):
            rows = _container(resources, 'api')['detail']['Config']['Env']
            rows[:] = [row for row in rows if not row.startswith('PARITY_READ_PASSWORD=')]

        def swapped_read_credential(resources):
            _set_env(resources, 'api', 'PARITY_READ_PASSWORD', self.APP_PASSWORD)

        for name, mutate in (('read-role', read_role), ('read-password', read_password),
                             ('foreign-application-password', foreign_application_password),
                             ('missing-read-credential', missing_read_credential),
                             ('swapped-read-credential', swapped_read_credential)):
            with self.subTest(name=name), self.assertRaises(ToolError):
                self._check(mutate)

    def test_api_environment_key_set_is_closed(self):
        """api 容器多收任何键都拒绝：owner 口令、额外服务地址或改动的密钥。"""
        def owner_password(resources):
            _set_env(resources, 'api', 'PARITY_DB_PASSWORD', 'owner')

        def extra_key(resources):
            _set_env(resources, 'api', 'REDIS_URL', 'redis://redis:6379/0')

        def other_secret(resources):
            _set_env(resources, 'api', 'JWT_SECRET', 'z' * 64)

        for name, mutate in (('owner-password', owner_password), ('extra-key', extra_key),
                             ('other-secret', other_secret)):
            with self.subTest(name=name), self.assertRaises(ToolError):
                self._check(mutate)

    def test_runtime_credentials_are_closed_and_role_specific(self):
        """runtime.env 缺项/多键、非十六进制口令或两角色共用口令都拒绝。"""
        cases = {'missing': {key: value for key, value in self.credentials.items()
                             if key != 'PARITY_APP_PASSWORD'},
                 'extra': dict(self.credentials, PARITY_UNKNOWN='x'),
                 'non-hex': dict(self.credentials, PARITY_APP_PASSWORD='app-secret'),
                 'shared': dict(self.credentials, PARITY_APP_PASSWORD=self.READ_PASSWORD)}
        for name, credentials in cases.items():
            with self.subTest(name=name):
                self.write_env(credentials)
                with self.assertRaises(ToolError):
                    self._check()
        self.write_env(self.credentials)
        self.assertEqual(self._check(), 'container-api')

    def test_missing_runtime_env_is_refused(self):
        """私有 runtime.env 不可读时立即拒绝，不用容器注入值兜底。"""
        self.env_file.unlink()
        with self.assertRaises(ToolError):
            self._check()

    def test_extra_missing_and_renamed_services_are_rejected(self):
        """多出、缺失或改名的服务一律拒绝。"""
        def extra(resources):
            resources.append({'kind': 'container', 'id': 'container-worker',
                              'labels': {'com.docker.compose.service': 'worker'}, 'detail': {}})

        def missing(resources):
            resources.remove(_container(resources, 'python-rpc'))

        def renamed(resources):
            _container(resources, 'python-rpc')['labels']['com.docker.compose.service'] = 'python-rpc-x'

        for name, mutate in (('extra', extra), ('missing', missing), ('renamed', renamed)):
            with self.subTest(name=name), self.assertRaises(ToolError):
                self._check(mutate)

    def test_unknown_network_and_volume_are_rejected(self):
        """多出的网络或缺失的卷被拒绝。"""
        def third_network(resources):
            resources.append({'kind': 'network', 'id': 'net-extra',
                              'labels': {'com.docker.compose.network': 'extra'}, 'detail': {}})

        def missing_volume(resources):
            resources.remove(next(r for r in resources if r['id'] == 'vol-storage_data'))

        for name, mutate in (('network', third_network), ('volume', missing_volume)):
            with self.subTest(name=name), self.assertRaises(ToolError):
                self._check(mutate)

    def test_rpc_service_exposure_and_mount_changes_are_rejected(self):
        """RPC 服务出现在 edge 网络、发布端口或被挂载时拒绝。"""
        def on_edge(resources):
            _container(resources, 'python-rpc')['detail']['NetworkSettings']['Networks']['edge'] = {
                'NetworkID': 'net-edge'}

        def published(resources):
            _container(resources, 'python-rpc')['detail']['NetworkSettings']['Ports']['18002/tcp'] = [
                {'HostIp': '0.0.0.0', 'HostPort': '18002'}]

        def mounted(resources):
            _container(resources, 'python-rpc')['detail']['Mounts'] = [
                _mount('storage_data', '/workspace/backend/storage', True)]

        def privileged(resources):
            _container(resources, 'python-rpc')['detail']['HostConfig']['Privileged'] = True

        for name, mutate in (('edge', on_edge), ('published', published), ('mounted', mounted),
                             ('privileged', privileged)):
            with self.subTest(name=name), self.assertRaises(ToolError):
                self._check(mutate)

    def test_rpc_service_identity_and_health_changes_are_rejected(self):
        """RPC 服务的健康状态、镜像或启动命令被改动时拒绝。"""
        def unhealthy(resources):
            _container(resources, 'python-rpc')['detail']['State']['Health']['Status'] = 'starting'

        def foreign_image(resources):
            _container(resources, 'python-rpc')['detail']['Image'] = 'sha256:' + 'f' * 64

        def direct_bind(resources):
            _container(resources, 'python-rpc')['detail']['Config']['Cmd'] = [
                'python', '-m', 'tools.migration_parity.rpc_service', '--bind', '0.0.0.0:18002']

        for name, mutate in (('unhealthy', unhealthy), ('image', foreign_image), ('bind', direct_bind)):
            with self.subTest(name=name), self.assertRaises(ToolError):
                self._check(mutate)

    def test_rpc_service_credentials_must_match_the_read_only_runtime(self):
        """RPC 服务凭据必须与只读运行时一致，owner 口令或角色即拒绝。"""
        def owner_password(resources):
            _set_env(resources, 'python-rpc', 'PGPASSWORD', 'owner')

        def owner_role(resources):
            _set_env(resources, 'python-rpc', 'DATABASE_URL_ASYNC',
                     'postgresql+asyncpg://postgres:owner@db:5432/questionbank_parity')

        def other_password(resources):
            _set_env(resources, 'python-rpc', 'DATABASE_URL_SYNC',
                     'postgresql+psycopg2://parity_java_read:' + 'z' * 64 + '@db:5432/questionbank_parity')

        def other_secret(resources):
            _set_env(resources, 'python-rpc', 'JWT_SECRET', 'z' * 64)

        def redis_config(resources):
            _set_env(resources, 'python-rpc', 'REDIS_URL', 'redis://redis:6379/0')

        def bypass(resources):
            _set_env(resources, 'python-rpc', 'AUTH_BYPASS_FOR_TEST', '1')

        def application_password(resources):
            _set_env(resources, 'python-rpc', 'DATABASE_URL_SYNC',
                     'postgresql+psycopg2://parity_java_read:' + self.APP_PASSWORD + '@db:5432/questionbank_parity')

        def application_role(resources):
            _set_env(resources, 'python-rpc', 'DATABASE_URL_ASYNC',
                     'postgresql+asyncpg://parity_java_app:' + self.READ_PASSWORD + '@db:5432/questionbank_parity')

        for name, mutate in (('owner-password', owner_password), ('owner-role', owner_role),
                             ('other-password', other_password), ('other-secret', other_secret),
                             ('redis', redis_config), ('bypass', bypass),
                             ('application-password', application_password),
                             ('application-role', application_role)):
            with self.subTest(name=name), self.assertRaises(ToolError):
                self._check(mutate)

    def test_api_target_must_be_the_container_name(self):
        """api 的 PYTHON_RPC_TARGET 必须按容器名；缺失、回环或宿主地址都拒绝。"""
        def missing(resources):
            rows = _container(resources, 'api')['detail']['Config']['Env']
            rows[:] = [row for row in rows if not row.startswith('PYTHON_RPC_TARGET=')]

        def loopback(resources):
            _set_env(resources, 'api', 'PYTHON_RPC_TARGET', '127.0.0.1:18002')

        def host_address(resources):
            _set_env(resources, 'api', 'PYTHON_RPC_TARGET', 'host.docker.internal:18002')

        for name, mutate in (('missing', missing), ('loopback', loopback), ('host', host_address)):
            with self.subTest(name=name), self.assertRaises(ToolError):
                self._check(mutate)
