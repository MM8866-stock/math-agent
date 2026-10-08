"""Closed Java execution contract and resource-free report/artifact validation."""
import hashlib
import json
import os
import re
from pathlib import Path
import stat
import zipfile
import xml.etree.ElementTree as ET

from .test_env_policy import checked_args, digest, fields, require, sequence, text

JAR = '/workspace/backend-java/target/backend-java-0.1.0-SNAPSHOT.jar'
EXECUTION = dict(worker_resource='python', target_resource='java', migration_user='test_java',
                 application_user='test_java_app', read_user='test_java_read',
                 identity_origin='http://127.0.0.1:18002',
                 reference_origin='http://127.0.0.1:18003', endpoint_namespace='java', jar_path=JAR)
CLASSES = {'PaperMappingIT': ('com.mathagent.backend.persistence.PaperMappingIT', 1),
           'RequestContractIT': ('com.mathagent.backend.api.RequestContractIT', 36),
           'PaperQueriesIT': ('com.mathagent.backend.persistence.PaperQueriesIT', 2),
           'QuestionQueriesIT': ('com.mathagent.backend.persistence.QuestionQueriesIT', 4),
           'QuestionReadIT': ('com.mathagent.backend.api.QuestionReadIT', 9),
           'QuestionDeletionIT': ('com.mathagent.backend.application.QuestionDeletionIT', 3),
           'PaperEditIT': ('com.mathagent.backend.application.PaperEditIT', 5),
           'QuestionEditIT': ('com.mathagent.backend.application.QuestionEditIT', 12),
           'ReviewPolicyIT': ('com.mathagent.backend.application.ReviewPolicyIT', 6),
           'CandidateReviewIT': ('com.mathagent.backend.application.CandidateReviewIT', 8),
           'BatchReviewIT': ('com.mathagent.backend.application.BatchReviewIT', 5),
           'AssetHttpIT': ('com.mathagent.backend.api.AssetHttpIT', 6),
           'AssetFigureIT': ('com.mathagent.backend.api.AssetFigureIT', 6),
           'AssetCandidateFigureIT': ('com.mathagent.backend.api.AssetCandidateFigureIT', 3),
           'AssetBundleIT': ('com.mathagent.backend.api.AssetBundleIT', 16),
           'PaperDeletionIT': ('com.mathagent.backend.application.PaperDeletionIT', 3),
           'ZjwCandidateReviewIT': ('com.mathagent.backend.application.ZjwCandidateReviewIT', 4),
           'ModelProviderIT': ('com.mathagent.backend.api.ModelProviderIT', 3),
           'ModelBindingIT': ('com.mathagent.backend.api.ModelBindingIT', 3),
           'ModelProviderDeleteIT':
               ('com.mathagent.backend.api.ModelProviderDeleteIT', 4),
           'ModelProviderDisableIT':
               ('com.mathagent.backend.api.ModelProviderDisableIT', 4),
           'ModelProviderCreateIT':
               ('com.mathagent.backend.api.ModelProviderCreateIT', 4),
           'ModelBindingLifecycleIT':
               ('com.mathagent.backend.api.ModelBindingLifecycleIT', 3),
           'ModelBindingDraftIT':
               ('com.mathagent.backend.api.ModelBindingDraftIT', 3),
           'ModelBindingDeleteIT':
               ('com.mathagent.backend.api.ModelBindingDeleteIT', 3),
           'ModelProviderProbeIT':
               ('com.mathagent.backend.api.ModelProviderProbeIT', 4),
           'ModelProviderTestIT':
               ('com.mathagent.backend.api.ModelProviderTestIT', 3),
           'ModelProviderDiscoveryIT':
               ('com.mathagent.backend.api.ModelProviderDiscoveryIT', 4),
           'ModelProviderUpdateIT':
               ('com.mathagent.backend.api.ModelProviderUpdateIT', 3),
           'ModelPriceIT': ('com.mathagent.backend.api.ModelPriceIT', 3),
           'ModelUsageIT': ('com.mathagent.backend.api.ModelUsageIT', 16),
           'ModelProviderSuccessIT': ('com.mathagent.backend.api.ModelProviderSuccessIT', 7),
           'ModelBindingActivationIT': ('com.mathagent.backend.api.ModelBindingActivationIT', 5),
           'ModelUsageWindowsIT': ('com.mathagent.backend.api.ModelUsageWindowsIT', 7),
           'ReviewVisibilityIT': ('com.mathagent.backend.application.ReviewVisibilityIT', 14),
           'SimilarityQueriesIT': ('com.mathagent.backend.persistence.SimilarityQueriesIT', 4),
           'SimilarityQueriesQuarantinedIT': (
               'com.mathagent.backend.persistence.SimilarityQueriesQuarantinedIT', 1),
           'SimilarityQueriesUnboundIT': (
               'com.mathagent.backend.persistence.SimilarityQueriesUnboundIT', 1)}


def artifact(path=JAR):
    """读取 JAR 字节并校验大小与 BOOT-INF 中的 build_sha，返回 jar_sha256 与 build_sha。"""
    path = Path(path)
    require(not path.is_symlink())
    with path.open('rb') as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and 0 < info.st_size < 128 * 1024 * 1024)
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        stream.seek(0)
        with zipfile.ZipFile(stream) as jar:
            raw = jar.read('BOOT-INF/classes/isolated-build.properties')
    require(len(raw) < 256)
    line = raw.decode('ascii').strip()
    require(line.startswith('build_sha='))
    head = line[len('build_sha='):]
    text(head, r'[a-f0-9]{40}')
    require(head != '0' * 40)
    return dict(jar_sha256=digest, build_sha=head)


def _credentials(value, run_id, username):
    fields(value, 'run_id username password jwt_secret')
    require(value['run_id'] == run_id and value['username'] == username)
    text(value['password'], r'[a-f0-9]{64}')
    text(value['jwt_secret'], r'[a-f0-9]{64}')
    return value


def read_credentials(value, run_id):
    """IT 验证/零写读回专用只读账号；绝不用于应用或参考进程。"""
    return _credentials(value, run_id, 'test_java_read')


def application_credentials(value, run_id):
    """生产等价的可锁应用账号；只用于应用进程与 Python 参考进程。"""
    return _credentials(value, run_id, 'test_java_app')


_BODY = re.compile(r"expected: <(.*?)> but was: <(.*?)>", re.S)


def _diff_hints(message, limit=6):
    """从 JUnit 的 expected/actual 里找出前几处差异路径。

    断言原文把两个完整 JSON 塞在一行里，人眼找不出差异；这里递归比对并只报路径与取值。
    """
    match = _BODY.search(message)
    if match is None:
        return []
    try:
        left = json.loads(match.group(1))
        right = json.loads(match.group(2))
    except ValueError:
        return []
    found = []

    def walk(path, a, b):
        if len(found) >= limit or a == b:
            return
        if isinstance(a, dict) and isinstance(b, dict):
            for key in sorted(set(a) | set(b)):
                walk(path + "." + key, a.get(key, "<missing>"), b.get(key, "<missing>"))
            return
        if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
            for index, (x, y) in enumerate(zip(a, b)):
                walk("%s[%d]" % (path, index), x, y)
            return
        found.append("%s python=%s java=%s" % (path, json.dumps(a, ensure_ascii=False)[:80],
                                               json.dumps(b, ensure_ascii=False)[:80]))

    walk("$", left, right)
    return found


def _dump_reports(paths, selected, code):
    """报告不符时把实际类名与失败用例打到 stderr。

    这一层原来只抛 TEST_ENV_POLICY，失败原因（哪条用例红了、哪个类没出报告）
    全被吞掉，排查只能靠猜。诊断只进 stderr，不影响 stdout 的结果 JSON。
    """
    import sys as _sys
    print('JAVA_IT_REPORTS rc=%s expected_classes=%d actual_reports=%d missing=%s'
          % (code, len(selected), len(paths), sorted(set(selected) - {p.name[5:-4] for p in paths})),
          file=_sys.stderr)
    for path in sorted(paths):
        try:
            raw = path.read_bytes()
            # 与下方正式校验同一道防线：报告里不允许出现 DOCTYPE/ENTITY。
            if b'<!DOCTYPE' in raw or b'<!ENTITY' in raw:
                raise ValueError('doctype')
            suite = ET.fromstring(raw)
        except Exception as error:
            print('  unreadable %s: %s' % (path.name, error), file=_sys.stderr)
            continue
        bad = [case.attrib.get('name') for case in suite.iter('testcase')
               if list(case.iter('failure')) or list(case.iter('error'))]
        print('  %s tests=%s failures=%s errors=%s skipped=%s red=%s'
              % (suite.attrib.get('name'), suite.attrib.get('tests'), suite.attrib.get('failures'),
                 suite.attrib.get('errors'), suite.attrib.get('skipped'), bad[:20]), file=_sys.stderr)
        # 只报用例名等于让人再跑一遍去猜。Java/Python 比对失败时把**首个差异路径**打出来 ——
        # 完整响应动辄上千字符，看两个大 JSON 找不出差异在哪。
        for case in suite.iter('testcase'):
            for tag in ('failure', 'error'):
                node = case.find(tag)
                if node is None:
                    continue
                message = (node.attrib.get('message') or '').strip().replace('\n', ' | ')
                print('    %s: %s' % (case.attrib.get('name'), message[:200]), file=_sys.stderr)
                if not message:
                    # error 元素的异常正文不在 message 属性里；不打出来就只看到空消息。
                    body = (node.text or '').strip().splitlines()
                    for line in body[:4]:
                        print('      %s' % line.strip()[:220], file=_sys.stderr)
                    if not body:
                        # 连正文都是空的：把原始 XML 片段打出来，否则无从下手。
                        raw = ET.tostring(case, encoding='unicode')[:500].replace('\n', ' ')
                        print('      raw %s' % raw, file=_sys.stderr)
                for hint in _diff_hints(message):
                    print('      diff %s' % hint, file=_sys.stderr)


def reports(directory, args, code):
    """校验 surefire XML 报告的数量、类名与零失败/零跳过，返回各类用例数。"""
    checked_args('java-test', args)
    selected = {CLASSES[name][0]: CLASSES[name][1] for name in args[1][len('-Dit.test='):].split(',')}
    paths = list(Path(directory).glob('TEST-*.xml'))
    if not (code == 0 and len(paths) == len(selected)):
        _dump_reports(paths, selected, code)
        require(False)
    result = {}
    for path in paths:
        require(not path.is_symlink() and path.is_file() and path.stat().st_size <= 4 * 1024 * 1024)
        raw = path.read_bytes()
        require(b'<!DOCTYPE' not in raw and b'<!ENTITY' not in raw)
        suite = ET.fromstring(raw)
        name = suite.attrib['name']
        require(suite.tag == 'testsuite' and name in selected and name not in result)
        require(path.name == 'TEST-' + name + '.xml')
        counts = {k: int(suite.attrib[k]) for k in ('tests', 'failures', 'errors', 'skipped')}
        cases = suite.findall('testcase')
        require(counts['tests'] == selected[name] == len(cases) and counts['tests'] > 0)
        require(all(counts[k] == 0 for k in ('failures', 'errors', 'skipped')))
        require(all(case.attrib.get('classname') == name for case in cases))
        require(len({case.attrib['name'] for case in cases}) == len(cases))
        require(all(not list(suite.iter(tag)) for tag in ('failure', 'error', 'skipped')))
        result[name] = counts
    require(set(result) == set(selected))
    return result


# 两个 RPC 集成类：精确用例数与各自自写的脱敏证据文件。
CLASSES.update({'PythonCapabilitiesIT': ('com.mathagent.backend.integration.python.PythonCapabilitiesIT', 32),
                'RpcAuthIT': ('com.mathagent.backend.integration.python.RpcAuthIT', 10)})
EVIDENCE = {'PythonCapabilitiesIT': ('it-evidence.json', 'python-capabilities'),
            'RpcAuthIT': ('rpc-auth-evidence.json', 'rpc-auth')}
# 与 Java RpcErrorMapper / Python app.utils.errors 同一业务码矩阵的子集（只含两条读方法可达的码）。
HTTP_STATUS = {'RPC_UNAVAILABLE': 503, 'RPC_TIMEOUT': 504, 'RPC_CANCELLED': 503,
               'RPC_PROTOCOL_ERROR': 502, 'RESOURCE_NOT_FOUND': 404, 'PERMISSION_DENIED': 403,
               'INVALID_TOKEN': 401, 'VALIDATION_ERROR': 400, 'IDEMPOTENCY_CONFLICT': 409,
               'TASK_NOT_RETRYABLE': 422}
RPC_MESSAGES = {'RPC_UNAVAILABLE': '处理服务暂时不可用，尚未确认操作结果。',
                'RPC_TIMEOUT': '等待处理服务响应超时，尚未确认操作结果。',
                'RPC_CANCELLED': '与处理服务的请求连接已取消，尚未确认操作结果。',
                'RPC_PROTOCOL_ERROR': '处理服务响应异常，尚未确认操作结果。'}
SAFE_MESSAGES = frozenset({'Import job not found', 'Administrator permission required',
                           'Permission denied', 'Invalid token', 'Token expired',
                           'Invalid authentication metadata', 'Exactly one authorization is required',
                           'Missing or malformed bearer token', 'Token missing user_id',
                           'Invalid user_id in token', 'Invalid role in token',
                           '无权访问该导入任务的未发布材料', 'Token has expired', 'Invalid import query',
                           'Invalid job_id', 'Invalid batch_id', 'Import batch not found',
                           'Invalid zjw batch request',
                           'URL query contains forbidden credential fields',
                           'Only the batch creator or an administrator may cancel discovery',
                           'Only failed import jobs may be retried',
                           'Only administrators may control reprocessing jobs',
                           'Only the creator may control this import',
                           'Import job is not terminal',
                           'Only administrators may reprocess imports',
                           'Paper not found',
                           'Selected artifacts must belong to this paper',
                           'Unsupported reprocess mode',
                           'Validated MinerU artifacts are required',
                           'Validated standard PDF is required',
                           'Invalid reprocess request',
                           'Running import cannot be deleted',
                           '原页与当前标准 PDF 不一致',
                           'Request could not be completed',
                           # 批次清单列表与执行控制（J3 保留批次）新增的同步文案。
                           'Invalid import batch query',
                           'Invalid item_id',
                           'ZJW batch not found',
                           'Batch item not found',
                           'Only the owner or administrator may control this batch',
                           'Manifest is not ready; discovery must complete first',
                           'Use resume for paused batches; completed/cancelled batches cannot start',
                           'Only paused batches can resume',
                           'Completed batches cannot be cancelled',
                           'Cancelled batches cannot retry',
                           'Only failed items may be retried'})
# 终态文案带当前状态，无法整串白名单；只放行这个前缀与已知状态后缀。
TERMINAL_PREFIX = 'Discovery is already terminal: '
TERMINAL_STATUSES = ('completed', 'failed', 'cancelled')
# 逐 kind 的方法集合：capabilities IT 是方法覆盖门禁，auth IT 是身份门禁。
RPC_METHODS = {
    'python-capabilities': {'ListImportJobs', 'GetImportJob', 'GetImportBatch',
                            'SubmitZjwBatch', 'CancelImportDiscovery',
                            'CancelImportJob', 'RetryImportJob', 'GetRecognitionOptions',
                            'ReprocessImportJob', 'DeleteImportJob', 'GetImportPagePreview',
                            'ListImportBatches', 'StartImportBatch', 'ResumeImportBatch',
                            'CancelImportBatchExecution', 'RetryImportBatchItem'},
    'rpc-auth': {'ListImportJobs', 'GetImportJob', 'GetImportBatch'},
}
TABLES = ('papers', 'import_batches', 'import_jobs', 'audit_events')
LEAKS = ('127.0.0.1', 'localhost', 'Traceback', 'Bearer ', '/tmp/', 'grpc')


def evidence_names(args):
    """所选 IT 组必须各自提供自己的证据文件，缺一个都不算绿灯。"""
    checked_args('java-test', args)
    return [EVIDENCE[name] for name in args[1][len('-Dit.test='):].split(',')]


def validate_rpc_evidence(value):
    """闭合的 RPC IT 证据：只接受真实观察到的脱敏信封、调用计数与零写读回。"""
    fields(value, 'kind http rpc readback')
    require(value['kind'] in ('python-capabilities', 'rpc-auth'))
    kind = value['kind']
    sequence(value['http'], nonempty=False)
    codes = []
    for item in value['http']:
        fields(item, 'name status code message request_id')
        text(item['name'])
        require(item['name'] == item['code'])
        require(item['code'] in HTTP_STATUS)
        require(type(item['status']) is int and item['status'] == HTTP_STATUS[item['code']])
        message = item['message']
        if item['code'] in RPC_MESSAGES:
            require(message == RPC_MESSAGES[item['code']])
        elif item['code'] == 'IDEMPOTENCY_CONFLICT':
            # 发现冲突的文案带当前状态，只放行已知后缀；批次执行控制（start/resume）的
            # 冲突是静态审定文案，走同一份 SAFE_MESSAGES 白名单。
            require((message.startswith(TERMINAL_PREFIX)
                     and message[len(TERMINAL_PREFIX):] in TERMINAL_STATUSES)
                    or message in SAFE_MESSAGES)
        else:
            require(message in SAFE_MESSAGES)
        request_id = item['request_id']
        require(request_id is None or (type(request_id) is str
                                       and len(request_id) <= 128 and request_id.strip() == request_id))
        codes.append(item['code'])
    if kind == 'python-capabilities':
        require(set(RPC_MESSAGES) <= set(codes))
    else:
        require('INVALID_TOKEN' in codes and 'RESOURCE_NOT_FOUND' in codes)
        require(not set(RPC_MESSAGES) & set(codes))
    rpc = value['rpc']
    fields(rpc, 'calls sessions_opened sessions_closed cancels methods')
    for key in ('calls', 'sessions_opened', 'sessions_closed', 'cancels'):
        require(type(rpc[key]) is int and 0 <= rpc[key] <= 100000)
    require(rpc['calls'] > 0 and rpc['sessions_opened'] == rpc['sessions_closed'] > 0)
    require(rpc['cancels'] == (3 if kind == 'python-capabilities' else 0))
    sequence(rpc['methods'])
    require(set(rpc['methods']) == RPC_METHODS[kind])
    readback = value['readback']
    fields(readback, 'before_sha256 after_sha256 tables alembic redis_keys redis_keys_after')
    digest(readback['before_sha256'])
    require(readback['before_sha256'] == readback['after_sha256'])
    tables = readback['tables']
    require(type(tables) is dict and set(tables) == set(TABLES))
    require(all(type(count) is int and count > 0 for count in tables.values()))
    text(readback['alembic'])
    require(type(readback['redis_keys']) is str and readback['redis_keys'])
    require(readback['redis_keys'] == readback['redis_keys_after'])
    for leak in LEAKS:
        require(leak not in str(value))
    return value
