"""S1-02.5 single Java target. No suite expansion and no baseline approval."""
import base64
import hashlib
import os
from pathlib import Path
import re
import secrets
import subprocess
import time

from . import environment as env
from . import test_build_identity as source
from .evidence import validate_fingerprints
from .format import canonical_bytes
from .model import ToolError
from .runtime import ensure_inactive, remove_control, runtime_lock, write_control
from .test_docker_image import pack

COMPOSE = env.ROOT / 'tools/migration_parity/compose.parity-java.yml'
ORIGIN = 'http://127.0.0.1:18001'
CASES = {'A-health-001', 'A-paper-list-empty-001', 'A-paper-detail-001'}
RPC_CASES = {'R-import-list-001', 'R-import-detail-001'}
READ_CASES = {'A-health-001', 'A-paper-list-001', 'A-paper-detail-001'}
QUESTION_CASES = {'A-question-list-001', 'A-question-list-002', 'A-question-list-003', 'A-question-detail-001',
                  'A-question-papers-001', 'A-question-audit-001', 'A-paper-questions-001', 'A-paper-history-001',
                  'A-paper-audit-001'}
REVIEW_CASES = {'A-review-list-001', 'A-review-list-002', 'A-review-list-003', 'A-review-list-004',
                'A-review-context-001', 'A-review-context-002', 'A-review-context-003',
                'A-review-context-004', 'A-review-context-005', 'A-review-context-006',
                'A-review-context-007', 'A-question-duplicates-001', 'A-question-duplicates-002',
                'A-question-similar-001', 'A-question-similar-002', 'A-question-similar-003',
                'A-question-similar-004'}
REVIEW_QUARANTINE_CASES = {'A-question-similar-quarantine-001'}
REVIEW_UNBOUND_CASES = {'A-question-similar-unbound-001'}
# S2-04 候选写路径：编辑、批准、重复关联与驳回。
CANDIDATE_REVIEW_CASES = {'B-candidate-update-001', 'B-candidate-update-002',
                          'B-candidate-update-003', 'B-candidate-approve-001',
                          'B-candidate-approve-002', 'B-candidate-approve-003',
                          'B-candidate-approve-004', 'B-candidate-approve-005',
                          'B-candidate-approve-006', 'B-candidate-link-duplicate-001',
                          'B-candidate-reject-001'}
# S2-03 版本化编辑：试卷与正式题各自的写读链，写场景互不共用同一行。
EDIT_CASES = {'B-question-edit-001', 'B-question-edit-null-001', 'B-question-edit-figures-001',
              'B-paper-edit-001'}
# S2-06 审核策略：空策略前态，case 内自行推进版本。
POLICY_CASES = {'A-policy-get-001', 'A-policy-get-002', 'B-policy-update-001',
                'B-policy-stale-001', 'B-policy-restore-001'}
# java_seed readback 需要显式 profile 参数的集合；papers 集仍走默认投影。
READBACK_PROFILES = ('stage1-rpc-v1', 'questions-v1', 'stage2-edit-v1',
                     'stage2-policy-v1', 'stage2-assets-v1', 'stage2-delete-v1', 'stage2-zjw-review-v1',
                     'stage2-review-read-v1',
                     'stage2-review-quarantine-v1', 'stage2-review-unbound-v1',
                     'stage2-review-write-v1')
ROLES = dict(api='java', worker=None, beat=None)
RPC_SERVICE = 'python-rpc'
RPC_TARGET = 'python-rpc:18002'
RPC_CMD = ['python', '-m', 'tools.migration_parity.rpc_service']
# api 用生产等价的应用角色（可对行锁表加锁），python-rpc 仍用纯只读角色；两者口令独立。
APP_USER = 'parity_java_app'
READ_USER = 'parity_java_read'
API_ENV_KEYS = {'JAVA_DATABASE_URL', 'JAVA_DATABASE_USER', 'JAVA_DATABASE_PASSWORD', 'PARITY_READ_PASSWORD',
                'JWT_SECRET', 'PYTHONPATH', 'PYTHON_RPC_TARGET',
                'MODEL_SECRET_ENCRYPTION_KEY'}
RPC_ENV_KEYS = {'ENV', 'AUTH_BYPASS_FOR_TEST', 'JWT_ALGORITHM', 'JWT_SECRET',
                'DATABASE_URL_ASYNC', 'DATABASE_URL_SYNC', 'PYTHONPATH'}
# 镜像自身 ENV 会出现在 Config.Env 中，不属于 compose 注入面。
IMAGE_ENV_KEYS = {'PATH', 'JAVA_HOME', 'PYTHON_VERSION', 'PYTHON_SHA256', 'PYTHONDONTWRITEBYTECODE'}
# runtime.env 的键集闭合：未知/缺失键一律拒绝，凭据不再从容器注入值反推。
RUNTIME_ENV_KEYS = {'PARITY_PROJECT', 'PARITY_ENV_ID', 'PARITY_IMAGE', 'PARITY_DB_PASSWORD', 'PARITY_READ_PASSWORD',
                    'PARITY_APP_PASSWORD', 'PARITY_JWT_SECRET', 'PARITY_FERNET_KEY'}
PASSWORD_PATTERN = re.compile('[0-9a-f]{64}')
FORBIDDEN_API_ENV_KEYS = {'PGPASSWORD', 'PARITY_DB_PASSWORD', 'JAVA_TOOL_OPTIONS', 'JDK_JAVA_OPTIONS'}
FORBIDDEN_RPC_ENV_KEYS = {'PGPASSWORD', 'PARITY_DB_PASSWORD', 'PARITY_READ_PASSWORD', 'PARITY_APP_PASSWORD',
                          'PARITY_FERNET_KEY', 'PGUSER', 'PGHOST', 'PGDATABASE', 'DATABASE_URL', 'STORAGE_ROOT',
                          'MODEL_SECRET_ENCRYPTION_KEY', 'REDIS_URL', 'CELERY_BROKER_URL',
                          'CELERY_RESULT_BACKEND', 'JAVA_TOOL_OPTIONS', 'JDK_JAVA_OPTIONS', 'AUTH_BYPASS'}
SERVICES = ['api', 'db', RPC_SERVICE, 'redis']
MOUNTS = {'api': 'storage_data', 'db': 'db_data', 'redis': 'redis_data'}
DESTINATIONS = {'api': '/workspace/backend/storage', 'db': '/var/lib/postgresql/data', 'redis': '/data'}
PINNED = {'db': 'pgvector/pgvector:pg16@sha256:ccc6e83d6e35e931dc7c5def2022729d5a6c370318d099181995567ff1fb4d6b',
          'redis': 'redis:7@sha256:c6eabf748fc7a61dbb5a705c78bcf3d6377b1127a97d0ce965c11c44ba46896f'}


def require(value, code='JAVA_PARITY_IDENTITY_MISMATCH'):
    """断言条件为真，否则抛指定错误码（默认 JAVA_PARITY_IDENTITY_MISMATCH）。"""
    if not value:
        raise ToolError(code)


def validate_identity(value, revision, jar, head):
    """校验运行身份字段与预期的语言、构建版本、JAR、库头与角色完全一致。"""
    require(value == dict(language='java', build_sha=revision, jar_sha256=jar,
                          schema_head=head, role='candidate', auth_bypass=False))
    require(value['auth_bypass'] is False)
    return value


def preflight(state):
    """S1-02 目标身份预检：只读私有 state，不连 Docker 或数据库。"""
    require(state.get('target') == 'java')
    require(env._project(state['project']))
    require(state['compose_sha256'] == source.sha(COMPOSE.read_bytes()), 'CLEANUP_ONLY')
    require(re.fullmatch('[a-f0-9]{40}', state['revision']) and state['revision'] != '0' * 40)
    require(re.fullmatch('sha256:[a-f0-9]{64}', state['image_id'] or '') is not None)
    return state


def init(path):
    """新建私有 runtime 目录，写入随机口令、固定 compose 配方与 state，返回项目与环境标识。"""
    host = env._endpoint()
    runtime = env._runtime(path, creating=True)
    revision = source.head(env.ROOT)
    try:
        runtime.mkdir(mode=0o700)
    except OSError:
        raise ToolError('RUNTIME_EXISTS') from None
    with runtime_lock(runtime):
        ident = secrets.token_hex(12)
        project = 'mathagent-parity-' + secrets.token_hex(6)
        values = dict(PARITY_PROJECT=project, PARITY_ENV_ID=ident,
                      PARITY_IMAGE='mathagent-parity-java:' + ident,
                      PARITY_DB_PASSWORD=secrets.token_hex(32), PARITY_READ_PASSWORD=secrets.token_hex(32),
                      PARITY_APP_PASSWORD=secrets.token_hex(32), PARITY_JWT_SECRET=secrets.token_hex(32),
                      PARITY_FERNET_KEY=base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())
        fd = os.open(runtime / 'runtime.env', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w') as stream:
            stream.write(''.join(f'{key}={value}\n' for key, value in values.items()))
            stream.flush()
            os.fsync(stream.fileno())
        # Pin a private recipe so source changes never prevent exact cleanup.
        fd = os.open(runtime / 'compose.yml', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(COMPOSE.read_bytes())
        state = dict(schema_version=2, target='java', project=project, environment_id=ident,
                     repo_root=str(env.ROOT), runtime_dir=str(runtime), compose_file=str(runtime / 'compose.yml'),
                     compose_sha256=source.sha(COMPOSE.read_bytes()), env_file=str(runtime / 'runtime.env'),
                     env_sha256=env._env_digest(runtime / 'runtime.env'), image=values['PARITY_IMAGE'],
                     image_id='', revision=revision, source_sha256='', jar_sha256='',
                     resource_ids={kind: [] for kind in env.KINDS}, docker_host=host, docker_context='')
        write_control(runtime, '.parity-runtime.json', dict(schema_version=2, environment_id=ident), exclusive=True)
        write_control(runtime, 'state.json', state, exclusive=True)
    return dict(project=project, environment_id=ident, target='java')


def validate_state(runtime, marker, state):
    """校验 state.json 与标记文件的字段闭包、摘要与 Docker 端点，返回 state。"""
    require(set(state) == set(('schema_version target project environment_id repo_root runtime_dir compose_file '
            'compose_sha256 env_file env_sha256 image image_id revision source_sha256 jar_sha256 '
            'resource_ids docker_host docker_context').split()), 'INVALID_RUNTIME_STATE')
    require(marker == dict(schema_version=2, environment_id=state['environment_id']))
    require(state['schema_version'] == 2 and state['target'] == 'java')
    require(re.fullmatch('[a-f0-9]{24}', state['environment_id']))
    env._project(state['project'])
    require(state['repo_root'] == str(env.ROOT) and state['runtime_dir'] == str(runtime))
    require(state['compose_file'] == str(runtime / 'compose.yml') and state['env_file'] == str(runtime / 'runtime.env'))
    require(state['compose_sha256'] == env._env_digest(runtime / 'compose.yml'))
    require(state['env_sha256'] == env._env_digest(runtime / 'runtime.env'))
    require(state['image'] == 'mathagent-parity-java:' + state['environment_id'])
    require(re.fullmatch('[a-f0-9]{40}', state['revision']) and state['revision'] != '0' * 40)
    require(re.fullmatch('sha256:[a-f0-9]{64}|', state['image_id']))
    require(all(re.fullmatch('[a-f0-9]{64}|', state[key]) for key in ('source_sha256', 'jar_sha256')))
    require(set(state['resource_ids']) == set(env.KINDS) and all(type(v) is list for v in state['resource_ids'].values()))
    require(state['docker_context'] == '' and state['docker_host'] == env._endpoint())
    return state


def context():
    """组装 Java 镜像构建上下文（含夹具与源清单），返回 tar 字节、head 与源摘要。"""
    recipe = source._read(env.ROOT, 'backend-java/Dockerfile')
    files, identity, _ = source.capture(env.ROOT, recipe)
    for name in ('tools/migration_parity/fixtures/papers.json',):
        files[name] = source._read(env.ROOT, name)
    inventory = {name: source.sha(data) for name, data in files.items()}
    files['parity-source.json'] = source.encoded(inventory)
    files['test-build-identity.json'] = source.encoded(dict(identity=identity))
    files['Dockerfile'] = recipe
    return pack(files), identity['head'], source.sha(source.encoded(inventory))


def build(runtime, state):
    """构建并登记 Java 镜像；已登记镜像直接复核复用，失败抛 JAVA_PARITY_BUILD_FAILED。"""
    ensure_inactive(runtime)
    env._verify(state)
    require(state['compose_sha256'] == source.sha(COMPOSE.read_bytes()), 'CLEANUP_ONLY')
    if state['image_id']:
        require(env._image(state) == state['image_id'])
        return dict(image_id=state['image_id'])
    data, revision, digest = context()
    require(revision == state['revision'])
    try:
        result = subprocess.run(['docker', 'build', '--tag', state['image'], '-'], input=data,
                                env={k: os.environ[k] for k in ('PATH', 'HOME', 'DOCKER_HOST') if k in os.environ},
                                capture_output=True, timeout=3600, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise ToolError('JAVA_PARITY_BUILD_FAILED') from None
    require(result.returncode == 0, 'JAVA_PARITY_BUILD_FAILED')
    state['image_id'] = env._image(state)
    state['source_sha256'] = digest
    write_control(runtime, 'state.json', state)
    return dict(image_id=state['image_id'], source_sha256=digest)


def runtime_credentials(state):
    """从私有 runtime.env 读回两个角色的口令，作为容器注入值的逐字参照。"""
    try:
        rows = Path(state['env_file']).read_text().splitlines()
    except (KeyError, OSError, TypeError):
        raise ToolError('JAVA_PARITY_IDENTITY_MISMATCH') from None
    values = {}
    for row in rows:
        if not row:
            continue
        key, separator, value = row.partition('=')
        require(separator == '=' and key not in values)
        values[key] = value
    require(set(values) == RUNTIME_ENV_KEYS)
    require(all(PASSWORD_PATTERN.fullmatch(values[key]) for key in
                ('PARITY_DB_PASSWORD', 'PARITY_READ_PASSWORD', 'PARITY_APP_PASSWORD', 'PARITY_JWT_SECRET')))
    # 两个角色必须各持独立口令：共用口令等于把只读账号升级成可加锁账号。
    require(values['PARITY_READ_PASSWORD'] != values['PARITY_APP_PASSWORD'])
    return values


def validate_api_env(settings, credentials):
    """api 容器环境面：应用角色连接加只读读回凭据；键集闭合、无 owner/写侧凭据。"""
    require(API_ENV_KEYS <= set(settings))
    require(set(settings) - IMAGE_ENV_KEYS == API_ENV_KEYS)
    require(not (FORBIDDEN_API_ENV_KEYS & set(settings)))
    require(settings['JAVA_DATABASE_URL'] == 'jdbc:postgresql://db:5432/questionbank_parity')
    require(settings['JAVA_DATABASE_USER'] == APP_USER)
    require(settings['JAVA_DATABASE_PASSWORD'] == credentials['PARITY_APP_PASSWORD'])
    require(settings['PARITY_READ_PASSWORD'] == credentials['PARITY_READ_PASSWORD'])
    require(settings['JWT_SECRET'] == credentials['PARITY_JWT_SECRET'])
    require(settings['PYTHONPATH'] == '/workspace:/workspace/backend')
    # 只允许按容器名连内部 RPC；宿主地址、回环或其它端口都拒绝。
    require(settings['PYTHON_RPC_TARGET'] == RPC_TARGET)
    return settings


def validate_rpc_env(rpc_settings, settings, credentials):
    """python-rpc 只读服务的环境面校验（可单测）。

    镜像自身 ENV（PATH/JAVA_HOME/PYTHON_* 等）必然出现在 Config.Env 中，不属于 compose
    注入面；严格性靠“扣掉镜像键后必须恰好等于 RPC_ENV_KEYS”，任何多余注入（owner 凭据、
    Redis/Celery、模型密钥、JVM 参数）都会失败。
    """
    require(RPC_ENV_KEYS <= set(rpc_settings))
    require(set(rpc_settings) - IMAGE_ENV_KEYS == RPC_ENV_KEYS)
    require(not (FORBIDDEN_RPC_ENV_KEYS & set(rpc_settings)))
    require(rpc_settings['ENV'] == 'development' and rpc_settings['AUTH_BYPASS_FOR_TEST'] == '0'
            and rpc_settings['JWT_ALGORITHM'] == 'HS256'
            and rpc_settings['PYTHONPATH'] == '/workspace:/workspace/backend')
    # 只读服务用只读角色自己的口令，不得复用应用角色的可锁凭据。
    authority = READ_USER + ':' + credentials['PARITY_READ_PASSWORD'] + '@db:5432/questionbank_parity'
    require(rpc_settings['DATABASE_URL_ASYNC'] == 'postgresql+asyncpg://' + authority)
    require(rpc_settings['DATABASE_URL_SYNC'] == 'postgresql+psycopg2://' + authority)
    require(rpc_settings['JWT_SECRET'] == settings['JWT_SECRET'])
    require(settings['JAVA_DATABASE_PASSWORD'] != credentials['PARITY_READ_PASSWORD'])
    return rpc_settings


def api(state, resources):
    """核对 compose 资源集合、网络、挂载、端口与 RPC 环境面，返回 api 容器 id。"""
    containers = [r for r in resources if r['kind'] == 'container']
    require(sorted(r['labels'].get('com.docker.compose.service') for r in containers) == SERVICES)
    networks = {r['labels'].get('com.docker.compose.network'): r for r in resources if r['kind'] == 'network'}
    require(set(networks) == {'default', 'edge'})
    require(networks['default']['detail']['Internal'] is True and networks['edge']['detail']['Internal'] is False)
    require(set(networks['default']['detail'].get('Containers', {})) == {r['id'] for r in containers})
    require(set(networks['edge']['detail'].get('Containers', {})) ==
            {r['id'] for r in containers if r['labels']['com.docker.compose.service'] == 'api'})
    volumes = {r['labels'].get('com.docker.compose.volume'): r['id'] for r in resources if r['kind'] == 'volume'}
    require(set(volumes) == {'db_data', 'redis_data', 'storage_data'})
    for container in containers:
        service = container['labels']['com.docker.compose.service']
        config = container['detail']
        # 只读 RPC 服务只允许挂 internal 网络，不得出现在 edge。
        expected_networks = {'default', 'edge'} if service == 'api' else {'default'}
        require({v['NetworkID'] for v in config['NetworkSettings']['Networks'].values()} ==
                {networks[n]['id'] for n in expected_networks})
        require(not config['HostConfig'].get('Privileged') and not config['HostConfig'].get('PidMode'))
        mounts = config['Mounts']
        if service == RPC_SERVICE:
            # RPC 只读查询不需要任何卷；多挂卷即拒绝。
            require(mounts == [])
        else:
            volume, destination = MOUNTS[service], DESTINATIONS[service]
            require(len(mounts) == 1 and mounts[0]['Type'] == 'volume' and mounts[0]['Name'] == volumes[volume]
                    and mounts[0]['Destination'] == destination and mounts[0]['RW'] is (service != 'api'))
        if service != 'api':
            require(not any(config['NetworkSettings']['Ports'].values()))
            if service == RPC_SERVICE:
                require(config['Image'] == state['image_id'])
            else:
                observed_image = env._json_output(env._docker(state, ['docker', 'image', 'inspect', PINNED[service]]))
                require(config['Image'] == observed_image[0]['Id'])
    item = next(r for r in containers if r['labels']['com.docker.compose.service'] == 'api')
    detail = item['detail']
    require(detail.get('Image') == state['image_id'])
    require(detail['NetworkSettings']['Ports'].get('18001/tcp') == [{'HostIp': '127.0.0.1', 'HostPort': '18001'}])
    require(not detail['NetworkSettings']['Ports'].get('18002/tcp'))
    require(detail['State'].get('Health', {}).get('Status') == 'healthy')
    require(detail['Config']['Cmd'] == ['java', '-jar', '/workspace/backend-java/target/backend-java-0.1.0-SNAPSHOT.jar',
                                      '--server.address=0.0.0.0', '--server.port=18001', '--isolated.identity.enabled=true'])
    settings = dict(row.split('=', 1) for row in detail['Config']['Env'])
    credentials = runtime_credentials(state)
    validate_api_env(settings, credentials)
    rpc = next(r for r in containers if r['labels']['com.docker.compose.service'] == RPC_SERVICE)
    rpc_detail = rpc['detail']
    require(rpc_detail.get('Image') == state['image_id'])
    require(rpc_detail['State'].get('Health', {}).get('Status') == 'healthy')
    require(rpc_detail['Config']['Cmd'] == RPC_CMD)
    rpc_settings = dict(row.split('=', 1) for row in rpc_detail['Config']['Env'])
    validate_rpc_env(rpc_settings, settings, credentials)
    return item['id']


def _observed_head(actual):
    """papers 读回给单数 schema_head；stage1-rpc-v1 走 rpc_seed 读回给 schema_heads 列表。"""
    if 'schema_head' in actual:
        return actual['schema_head']
    heads = actual.get('schema_heads')
    require(type(heads) is list and len(heads) == 1)
    return heads[0]


def observe(state, resources, profile='papers-v1', *, check_fixture=True):
    """在容器内读回物理事实与运行身份，并校验 Redis 为空、RPC 链路可达。

    ``check_fixture=False`` 只做与夹具无关的身份与链路核对。重置前那次漂移检查用它：
    那一步即将装入新夹具，而库里还是**上一个**夹具，按新 profile 读回必然不匹配，
    那不是漂移。新环境装好后仍由带夹具的完整读回把关。
    """
    ident = api(state, resources)
    actual = None
    if check_fixture:
        actual = env._json_output(env._docker(state, ['docker', 'exec', ident, 'python', '-m',
                                                         'tools.migration_parity.java_seed', 'readback',
                                                         *([profile] if profile in READBACK_PROFILES else [])]))
        require(actual['build_sha'] == state['revision'] and actual['source_sha256'] == state['source_sha256'])
        require(not state['jar_sha256'] or actual['jar_sha256'] == state['jar_sha256'])
    code = "import json,urllib.request; print(urllib.request.urlopen('http://127.0.0.1:18002/runtime-identity',timeout=5).read().decode())"
    identity = env._json_output(env._docker(state, ['docker', 'exec', ident, 'python', '-c', code]))
    if actual is not None:
        jar, head = actual['jar_sha256'], _observed_head(actual)
    else:
        # 无夹具读回时，JAR 摘要改用 state 记录的那份（第一次 prepare 成功后写入），
        # 仍是对身份 listener 自报值的独立核对，不是自己比自己。
        # state 里还没记录过（上一次 prepare 中途失败）时退回 listener 自报值 ——
        # 否则重置前的这次检查会永远失败，把 runtime 卡死到只能重建。
        jar = state['jar_sha256'] or identity['jar_sha256']
        head = identity['schema_head']
    validate_identity(identity, state['revision'], jar, head)
    require(env._compose(state, 'exec', '-T', 'redis', 'redis-cli', 'DBSIZE').strip() == '0')
    _link_probe(state, ident)
    return actual, identity


def _link_probe(state, ident):
    """api 必须能按容器名拨到只读 RPC 服务；接线断了在 502 之前就拒绝。"""
    code = ("import os,socket; host,port=os.environ['PYTHON_RPC_TARGET'].split(':'); "
            "socket.create_connection((host,int(port)),5).close(); print('RPC_LINK_OK')")
    require(env._docker(state, ['docker', 'exec', ident, 'python', '-c', code]).strip() == 'RPC_LINK_OK',
            'JAVA_PARITY_RPC_LINK')


def ticket_build(state):
    """构造票据中的构建身份块（语言/构建版本/镜像/源与 JAR 摘要）。"""
    return dict(kind='java-api', revision=state['revision'], image_id=state['image_id'],
                source_sha256=state['source_sha256'], jar_sha256=state['jar_sha256'])


def verify_claim(path, state, ticket):
    """在 claim 前复核 runtime 与票据绑定，并逐字比对已记录的物理读回。"""
    require(state['compose_sha256'] == source.sha(COMPOSE.read_bytes()), 'CLEANUP_ONLY')
    require(Path(path).name == ticket['prepare_id'] + '-environment.json')
    require(ticket['target'] == 'java' and ticket['origin'] == ORIGIN and ticket['roles'] == ROLES)
    require(ticket['environment_id'] == state['environment_id'] and ticket['build'] == ticket_build(state))
    require(ticket['auth_bypass'] is False and state['jar_sha256'])
    require(env._image(state) == state['image_id'])
    actual, _ = observe(state, env._verify(state), ticket['fixture_set'])
    recorded = env.read_control(Path(path).parent, ticket['evidence_file'])
    require(recorded['physical'] == actual)


def prepare(runtime, state, cases, case_id):
    """重置环境、起 compose 服务、读回指纹，写入证据与一次性票据后返回票据路径。"""
    ensure_inactive(runtime)
    suite, case = env._prepared_case(cases, case_id)
    profile = suite['fixture_set']
    allowed = {'papers-v1': CASES, 'papers-read-v2': READ_CASES,
               'stage1-rpc-v1': RPC_CASES, 'questions-v1': QUESTION_CASES,
               'stage2-edit-v1': EDIT_CASES,
               'stage2-policy-v1': POLICY_CASES,
               'stage2-review-read-v1': REVIEW_CASES,
               'stage2-review-quarantine-v1': REVIEW_QUARANTINE_CASES,
               'stage2-review-unbound-v1': REVIEW_UNBOUND_CASES,
               'stage2-review-write-v1': CANDIDATE_REVIEW_CASES}.get(profile)
    require(allowed is not None and case_id in allowed and suite['dependency_profile'] == 'none-v1',
            'PREPARATION_PROFILE_UNAVAILABLE')
    names = env.REGISTERED_SUITES.get(profile, ('python-smoke.json',))
    registered = [env._prepared_case(env.REQUESTS / name, case_id) for name in names]
    require(any(registered_case == case and (profile == 'papers-v1' or registered_suite == suite)
                for registered_suite, registered_case in registered),
            'PREPARATION_PROFILE_UNAVAILABLE')
    require(state['compose_sha256'] == source.sha(COMPOSE.read_bytes()), 'CLEANUP_ONLY')
    require(state['image_id'] and env._image(state) == state['image_id'], 'IMAGE_NOT_BUILT')
    resources = env._verify(state)
    remove_control(runtime, 'current-prepare.json')
    if resources:
        # Reject physical drift before resetting it away.
        if any(r['kind'] == 'container' and r['labels'].get('com.docker.compose.service') == 'api'
               and r['detail'].get('State', {}).get('Running') for r in resources):
            observe(state, resources, profile, check_fixture=False)
        env._down(runtime, state)
    try:
        for args in (('up', '-d', '--wait', 'db', 'redis'), ('run', '--rm', '--no-deps', 'migrate'),
                     ('run', '--rm', '--no-deps', 'seed'),
                     ('up', '-d', '--wait', '--no-deps', RPC_SERVICE), ('up', '-d', '--wait', '--no-deps', 'api')):
            if args == ('run', '--rm', '--no-deps', 'seed') and profile != 'papers-v1':
                args = (*args, 'python', '-m', 'tools.migration_parity.java_seed', 'seed', profile)
            env._compose(state, *args, timeout=300)
            resources = env._record(state, runtime)
        actual, identity = observe(state, resources, profile)
        readback = env._readback(state, profile)
        state['jar_sha256'] = actual['jar_sha256']
        write_control(runtime, 'state.json', state)
        readback.update(physical=actual, identity=identity)
        expected = {key: suite[key] for key in ('contract_revision', 'fixture_set', 'dependency_profile')}
        expected.update(schema_heads=readback['schema_heads'], fixture_sha256=readback['fixture_sha256'],
                        case_sha256=hashlib.sha256(canonical_bytes(case)).hexdigest())
        validate_fingerprints(expected)
        prepare_id = secrets.token_hex(16)
        evidence_file, ticket_file = prepare_id + '-readback.json', prepare_id + '-environment.json'
        write_control(runtime, evidence_file, readback, exclusive=True)
        now = int(time.time())
        ticket = dict(schema_version=1, environment_id=state['environment_id'], prepare_id=prepare_id,
                      case_id=case_id, target='java', origin=ORIGIN, prepared_at=now, expires_at=now + 300,
                      **expected, evidence_sha256=source.sha((runtime / evidence_file).read_bytes()),
                      evidence_file=evidence_file, build=ticket_build(state), roles=ROLES, auth_bypass=False)
        write_control(runtime, ticket_file, ticket, exclusive=True)
        write_control(runtime, 'current-prepare.json', dict(prepare_id=prepare_id))
        return dict(ticket=str(runtime / ticket_file), prepare_id=prepare_id)
    except BaseException:
        try:
            env._record(state, runtime)
        except (ToolError, OSError):
            pass
        raise
