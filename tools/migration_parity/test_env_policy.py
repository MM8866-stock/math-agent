"""Closed, resource-free S1-02 policy. Assertions are not resource ownership proof."""
import re
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from .model import ToolError

BACKEND_ROOT = Path(__file__).resolve().parents[2] / 'backend'
# S2-01.4 的 Python 参考组与 S1 参考组共用 runner，但都是精确文件、无通配；
# 未知文件、重复选择、通配或额外开关仍由 checked_args fail-closed 拒绝。
METRICS_RETENTION_TEST = 'tests/test_model_metrics_retention_closeout.py'
PYTHON_TESTS = frozenset({METRICS_RETENTION_TEST,
                          'tests/test_rpc_batches.py', 'tests/test_rpc_batch_handlers.py',
                          'tests/test_paper_api.py', 'tests/test_api_auth.py',
                          'tests/test_rpc_contract.py', 'tests/test_rpc_auth.py',
                          'tests/test_rpc_import_queries.py',
                          'tests/test_question_api.py', 'tests/test_review_text.py',
                          'tests/test_question_figure_references.py',
                          # S2-02.4 审核读取与相似查询的 Python 参考组。
                          'tests/test_review_api.py', 'tests/test_mineru_region_review_gate.py',
                          'tests/test_embedding_repository.py'})
PROFILES = ('backend-tests', 'rpc-tests')
PAPER_IT = frozenset({'PaperMappingIT', 'RequestContractIT', 'PaperQueriesIT'})
# S2-01 的题目/关联读组与 S1 读组共用 -Ppostgres-it，但各自要求不同的固定夹具。
QUESTION_IT = frozenset({'QuestionQueriesIT', 'QuestionReadIT', 'QuestionDeletionIT'})
# S2-02 审核读取与相似查询组：按绑定前态拆成三个夹具，因此三个 IT 类。
REVIEW_IT = frozenset({'ReviewVisibilityIT', 'SimilarityQueriesIT'})
REVIEW_QUARANTINE_IT = frozenset({'SimilarityQueriesQuarantinedIT'})
REVIEW_UNBOUND_IT = frozenset({'SimilarityQueriesUnboundIT'})
# S2-03 编辑组：试卷编辑复用 questions-v1 前态（试卷 version=1 与可编辑字段已具备）；
# 正式题编辑需要旧向量行，因此走 stage2-edit-v1。
EDIT_IT = frozenset({'PaperEditIT'})
QUESTION_EDIT_IT = frozenset({'QuestionEditIT'})
# S2-06 审核策略：空策略前态，三个管理员入口。
POLICY_IT = frozenset({'ReviewPolicyIT'})
# S2-04 候选写路径：编辑、批准、重复关联与驳回。
CANDIDATE_REVIEW_IT = frozenset({'CandidateReviewIT', 'BatchReviewIT'})
# S2-08 资产读取：试卷标准 PDF 复用 papers-read-v2 前态（固定 PDF 与关联/未关联两张卷）。
ASSET_IT = frozenset({'AssetHttpIT'})
# S2-08 题图读取需要 image/* 的文件行与产物行，走独立的 stage2-assets-v1。
ASSET_FIGURE_IT = frozenset({'AssetFigureIT'})
# reviews-12 的候选配图复用同一份前态：候选行与配图产物都在 stage2-assets-v1 里。
CANDIDATE_FIGURE_IT = frozenset({'AssetCandidateFigureIT'})
# imports-19 的逐题裁剪 PDF 复用同一份前态：job 的确认材料就在 stage2-assets-v1 里。
ASSET_BUNDLE_IT = frozenset({'AssetBundleIT'})
# S2-07 试卷删除用独立前态：三张试卷，乙的产物被共享题引用。
PAPER_DELETION_IT = frozenset({'PaperDeletionIT'})
# J2-3 组卷网候选写路径用独立前态：zjw_questions 材料包与 zjw_question_image 片段产物。
ZJW_REVIEW_IT = frozenset({'ZjwCandidateReviewIT'})
# J3-1 模型提供方列表：请求头密文用运行时 Fernet 密钥现算，含一个解不开的兜底样本。
MODEL_PROVIDER_IT = frozenset(
    {'ModelProviderIT', 'ModelBindingIT', 'ModelProviderDeleteIT',
     'ModelProviderDisableIT',
     'ModelProviderCreateIT',
     'ModelBindingLifecycleIT',
     'ModelBindingDraftIT',
     'ModelBindingDeleteIT',
     'ModelProviderProbeIT',
     'ModelProviderTestIT',
     'ModelProviderDiscoveryIT',
     'ModelProviderUpdateIT',
     'ModelPriceIT',
     'ModelUsageIT'})
MODEL_SUCCESS_IT = frozenset({'ModelProviderSuccessIT', 'ModelBindingActivationIT'})
USAGE_WINDOW_IT = frozenset({'ModelUsageWindowsIT'})
POSTGRES_IT = (PAPER_IT | QUESTION_IT | REVIEW_IT | REVIEW_QUARANTINE_IT
                | REVIEW_UNBOUND_IT | EDIT_IT | QUESTION_EDIT_IT | POLICY_IT
                | CANDIDATE_REVIEW_IT | ASSET_IT | ASSET_FIGURE_IT | CANDIDATE_FIGURE_IT | ASSET_BUNDLE_IT | PAPER_DELETION_IT | ZJW_REVIEW_IT | MODEL_PROVIDER_IT
                | MODEL_SUCCESS_IT | USAGE_WINDOW_IT)
# rpc-it 只随 postgres-it 同启，且只允许选择这两个真实 RPC 集成类。
RPC_IT = frozenset({'PythonCapabilitiesIT', 'RpcAuthIT'})
JAVA_TESTS = POSTGRES_IT | RPC_IT
# 每个 IT 类只对应一个固定夹具；没有映射的类不会被接受，映射内也不接受混合选择。
FIXTURES = {**{name: 'papers-read-v2' for name in PAPER_IT | ASSET_IT},
            **{name: 'stage2-assets-v1' for name in ASSET_FIGURE_IT | CANDIDATE_FIGURE_IT | ASSET_BUNDLE_IT},
            **{name: 'stage2-delete-v1' for name in PAPER_DELETION_IT},
            **{name: 'stage2-zjw-review-v1' for name in ZJW_REVIEW_IT},
            **{name: 'stage2-models-v1' for name in MODEL_PROVIDER_IT},
            **{name: 'stage3-model-success-v1' for name in MODEL_SUCCESS_IT},
            **{name: 'stage3-usage-windows-v1' for name in USAGE_WINDOW_IT},
            **{name: 'questions-v1' for name in QUESTION_IT},
            **{name: 'questions-v1' for name in EDIT_IT},
            **{name: 'stage2-edit-v1' for name in QUESTION_EDIT_IT},
            **{name: 'stage2-policy-v1' for name in POLICY_IT},
            **{name: 'stage2-review-write-v1' for name in CANDIDATE_REVIEW_IT},
            **{name: 'stage2-review-read-v1' for name in REVIEW_IT},
            **{name: 'stage2-review-quarantine-v1' for name in REVIEW_QUARANTINE_IT},
            **{name: 'stage2-review-unbound-v1' for name in REVIEW_UNBOUND_IT},
            'PythonCapabilitiesIT': 'stage3-rpc-batches-v1',
            'RpcAuthIT': 'stage1-rpc-v1'}
# 夹具属于哪个 profile：错 profile 的 IT 选择在改动任何前态之前就拒绝。
PROFILE_OF_FIXTURE = {'papers-read-v2': 'backend-tests', 'questions-v1': 'backend-tests',
                      'stage2-edit-v1': 'backend-tests',
                      'stage2-assets-v1': 'backend-tests',
                      'stage2-delete-v1': 'backend-tests',
                      'stage2-zjw-review-v1': 'backend-tests',
                      'stage2-models-v1': 'backend-tests',
                      'stage3-model-success-v1': 'backend-tests',
                      'stage3-usage-windows-v1': 'backend-tests',
                      'stage2-policy-v1': 'backend-tests',
                      'stage2-review-write-v1': 'backend-tests',
                      'stage3-rpc-batches-v1': 'rpc-tests',
                      'stage1-rpc-v1': 'rpc-tests', 'stage2-review-read-v1': 'backend-tests',
                      'stage2-review-quarantine-v1': 'backend-tests',
                      'stage2-review-unbound-v1': 'backend-tests'}


def require(condition):
    """断言条件为真，否则抛 TEST_ENV_POLICY。"""
    if not condition:
        raise ToolError('TEST_ENV_POLICY')


def fields(value, names):
    """要求字典的键集合与给定的空格分隔字段名完全一致。"""
    require(type(value) is dict and set(value) == set(names.split()))


def text(value, pattern=r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}'):
    """要求值是匹配给定正则的字符串。"""
    require(type(value) is str and re.fullmatch(pattern, value) is not None)


def digest(value, size=64):
    """要求值是给定长度的十六进制摘要字符串。"""
    text(value, '[a-f0-9]{' + str(size) + '}')


def sequence(value, nonempty=True):
    """要求值是最多 128 项的列表；nonempty 时不得为空。"""
    require(type(value) is list and len(value) <= 128 and (bool(value) or not nonempty))


def check_profile(profile):
    """校验 profile 属于已登记集合并返回它。"""
    require(type(profile) is str and profile in PROFILES)
    return profile


def _identity(value):
    fields(value, 'language build_sha jar_sha256 schema_head role auth_bypass')
    require(value['language'] in ('python', 'java'))
    digest(value['build_sha'], 40)
    text(value['schema_head'])
    require(value['auth_bypass'] is False)
    require(value['role'] == ('reference' if value['language'] == 'python' else 'candidate'))
    if value['language'] == 'java':
        digest(value['jar_sha256'])
    else:
        require(value['jar_sha256'] is None)


def validate_identity(expected, actual):
    """校验期望身份与实测身份各自闭合且完全相等，返回实测值。"""
    _identity(expected)
    _identity(actual)
    require(expected == actual)
    return actual


def validate_manifest(value):
    """以执行模式校验清单并返回原清单。"""
    return _validate_manifest(value, execution=True)


def validate_cleanup_manifest(value):
    """Ownership contract only: never grants test execution or renews timestamps."""
    return _validate_manifest(value, execution=False)


def _validate_manifest(value, *, execution):
    require(type(value) is dict and type(value.get('format_version')) is int)
    version = value['format_version']
    require(version in (1, 2, 3))
    recipe = 'compose_sha256' if version == 1 else 'build_recipe_sha256'
    fields(value, 'format_version run_id profile created_at expires_at head dirty_sha256 '
           f'{recipe} resources databases redis storage targets credential_file_sha256 active_lease_id'
           + (' execution' if version == 3 else ''))
    check_profile(value['profile'])
    text(value['run_id'])
    digest(value['head'], 40)
    if version >= 2:
        require(value['head'] != '0' * 40)
    for key in ('dirty_sha256', recipe, 'credential_file_sha256'):
        digest(value[key])
    times = []
    for key in ('created_at', 'expires_at'):
        text(value[key], r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:Z|[+-]\d{2}:\d{2})')
        try:
            times.append(datetime.fromisoformat(value[key]))
        except ValueError:
            raise ToolError('TEST_ENV_POLICY') from None
    now = datetime.now(timezone.utc)
    require(times[0] <= now and times[0] < times[1])
    if execution:
        require(now < times[1])
    if value['active_lease_id'] is not None:
        text(value['active_lease_id'])
    sequence(value['resources'])
    resources = {}
    for resource in value['resources']:
        fields(resource, 'id type runtime_id project_label network_ids image_digest mounts')
        text(resource['id'])
        require(resource['id'] not in resources)
        require(resource['type'] in ('container', 'network', 'volume'))
        require(resource['runtime_id'] == value['run_id'] == resource['project_label'])
        sequence(resource['network_ids'], nonempty=False)
        for network in resource['network_ids']:
            text(network)
        require(len(set(resource['network_ids'])) == len(resource['network_ids']))
        # Mount schema is deliberately not delivered; never accept arbitrary host mounts.
        require(type(resource['mounts']) is list and resource['mounts'] == [])
        if resource['type'] == 'container':
            text(resource['image_digest'], r'sha256:[a-f0-9]{64}')
            require(bool(resource['network_ids']))
        else:
            require(resource['image_digest'] is None and resource['network_ids'] == [])
        resources[resource['id']] = resource
    for resource in resources.values():
        for network in resource['network_ids']:
            require(network in resources and resources[network]['type'] == 'network')
    db = value['databases']
    fields(db, 'base python_test java_test host port allowed_users schema_head')
    require((db['base'], db['python_test'], db['java_test']) ==
            ('questionbank', 'questionbank_test', 'questionbank_java_test'))
    text(db['host'], r'[a-z][a-z0-9-]{0,62}')
    require(db['host'] != 'localhost')
    require(db['host'] in resources and resources[db['host']]['type'] == 'container')
    require(type(db['port']) is int and 1 <= db['port'] <= 65535)
    sequence(db['allowed_users'])
    for user in db['allowed_users']:
        text(user, r'[a-z_][a-z0-9_]{0,62}')
    require(len(set(db['allowed_users'])) == len(db['allowed_users']))
    text(db['schema_head'])
    redis = value['redis']
    fields(redis, 'resource_id db prefix')
    text(redis['resource_id'])
    require(redis['resource_id'] in resources and
            resources[redis['resource_id']]['type'] == 'container' and
            redis['resource_id'] != db['host'])
    require(type(redis['db']) is int and 0 <= redis['db'] <= 15)
    require(redis['prefix'] == value['run_id'] + ':')
    storage = value['storage']
    fields(storage, 'volume_id root')
    text(storage['volume_id'])
    require(storage['volume_id'] in resources and resources[storage['volume_id']]['type'] == 'volume')
    text(storage['root'], r'/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*')
    require(str(PurePosixPath(storage['root'])) == storage['root'])
    used = {db['host'], redis['resource_id'], storage['volume_id']}
    if version == 3:
        require(value['execution'] == dict(worker_resource='python', target_resource='java',
            migration_user='test_java', application_user='test_java_app', read_user='test_java_read',
            identity_origin='http://127.0.0.1:18002', reference_origin='http://127.0.0.1:18003',
            endpoint_namespace='java', jar_path='/workspace/backend-java/target/backend-java-0.1.0-SNAPSHOT.jar'))
        require('python' in resources and resources['python']['type'] == 'container')
        require(db['allowed_users'] == ['test_python', 'test_java', 'test_java_app', 'test_java_read'])
        require(len(value['targets']) == 1 and value['targets'][0]['language'] == 'java')
        require(value['targets'][0]['origin'] == 'http://java:18001')
        used.add('python')
    sequence(value['targets'])
    languages = []
    for target in value['targets']:
        fields(target, 'language image_digest jar_sha256 origin role auth_bypass')
        _identity(dict(language=target['language'], build_sha=value['head'],
                       jar_sha256=target['jar_sha256'], schema_head=db['schema_head'],
                       role=target['role'], auth_bypass=target['auth_bypass']))
        text(target['image_digest'], r'sha256:[a-f0-9]{64}')
        text(target['origin'], r'http://[a-z][a-z0-9-]{0,62}:[0-9]{1,5}')
        try:
            origin = urlsplit(target['origin'])
            require(origin.hostname not in ('localhost',) and origin.port is not None and origin.port > 0)
            require(origin.hostname in resources and resources[origin.hostname]['type'] == 'container')
            require(resources[origin.hostname]['image_digest'] == target['image_digest'])
            used.add(origin.hostname)
        except ValueError:
            raise ToolError('TEST_ENV_POLICY') from None
        languages.append(target['language'])
    require(len(set(languages)) == len(languages))
    for resource_id in tuple(used):
        used.update(resources[resource_id]['network_ids'])
    require(used == set(resources))
    return value


def checked_args(runner, args):
    """校验 runner 与其参数列表的取值闭包（含测试文件、选项与长度上限）。"""
    require(type(runner) is str and type(args) in (list, tuple) and len(args) <= 32)
    require(all(type(arg) is str for arg in args))
    if runner == 'python-test':
        selected = []
        index = 0
        options = set()
        while index < len(args):
            arg = args[index]
            if arg in ('-q', '-k'):
                require(arg not in options)
                options.add(arg)
                if arg == '-k':
                    index += 1
                    require(index < len(args))
                    text(args[index], r'[A-Za-z0-9_ () .-]{1,256}')
            else:
                require(arg in PYTHON_TESTS and arg not in selected)
                path = BACKEND_ROOT / arg
                require(not any(p.is_symlink() for p in (path, *path.parents)))
                require(path.is_file() and path.resolve().is_relative_to(BACKEND_ROOT.resolve()))
                selected.append(arg)
            index += 1
        require(bool(selected))
    elif runner == 'java-test':
        require(len(args) == 3 and args[2] == 'verify')
        require(args[1].startswith('-Dit.test='))
        tests = args[1][len('-Dit.test='):].split(',')
        require(bool(tests) and len(set(tests)) == len(tests) and set(tests) <= JAVA_TESTS)
        # rpc-it 必须与 postgres-it 同启；两组 IT 不可混选，避免伪造空 IT 绿灯。
        if args[0] == '-Ppostgres-it':
            require(set(tests) <= POSTGRES_IT)
        else:
            require(args[0] == '-Ppostgres-it,rpc-it' and set(tests) <= RPC_IT)
    elif runner == 'python-alembic':
        require(list(args) in (['heads'], ['upgrade', 'head'], ['check']))
    elif runner == 'python-lint':
        require(list(args) == ['ruff', 'check', 'app/'])
    else:
        raise ToolError('TEST_ENV_RUNNER')
    return True


def required_fixture(runner, args):
    """所选 IT 要求的唯一固定夹具；非 Java 运行器不消费夹具。

    只接受 FIXTURES 中的精确类名（checked_args 先拒绝未知/通配类），且一次选择只能落在
    同一个夹具上：混合两组夹具一律拒绝，绝不放宽为“至少包含”。
    """
    checked_args(runner, args)
    if runner != 'java-test':
        return None
    fixtures = {FIXTURES[name] for name in args[1][len('-Dit.test='):].split(',')}
    require(len(fixtures) == 1)
    return fixtures.pop()


def check_fixture_profile(fixture, profile):
    """夹具只能用在它所属的 profile 上；错配在改动任何前态之前就拒绝。"""
    require(fixture is None or PROFILE_OF_FIXTURE.get(fixture) == profile)
    return fixture
