"""RPC IT 证据闭合 schema 的单测：无 Docker、无数据库、无 IT 执行。"""
import copy
import unittest

from tools.migration_parity.model import ToolError
from tools.migration_parity.test_java_contract import (
    HTTP_STATUS, RPC_MESSAGES, RPC_METHODS, TABLES, evidence_names, validate_rpc_evidence)


def document(kind='python-capabilities'):
    """构造一份合法的 RPC IT 证据文档，按 kind 选择错误码集合与取消次数。"""
    if kind == 'python-capabilities':
        cases = [(code, RPC_MESSAGES[code]) for code in RPC_MESSAGES]
        cancels = 3
    else:
        cases = [('INVALID_TOKEN', 'Invalid token'), ('RESOURCE_NOT_FOUND', 'Import job not found')]
        cancels = 0
    http = [dict(name=code, status=HTTP_STATUS[code], code=code, message=message,
                 request_id='req-1') for code, message in cases]
    return dict(kind=kind, http=http,
                rpc=dict(calls=12, sessions_opened=5, sessions_closed=5, cancels=cancels,
                         methods=sorted(RPC_METHODS[kind])),
                readback=dict(before_sha256='a' * 64, after_sha256='a' * 64,
                              tables={name: 1 for name in TABLES}, alembic='0024_head',
                              redis_keys='{"dbsize":1,"keys":[]}',
                              redis_keys_after='{"dbsize":1,"keys":[]}'))


class RpcEvidenceTests(unittest.TestCase):
    """RPC IT 证据闭合 schema 的回归。"""
    def test_both_kinds_are_admitted(self):
        """两种 kind 的合法证据都能通过校验。"""
        for kind in ('python-capabilities', 'rpc-auth'):
            with self.subTest(kind=kind):
                value = document(kind)
                self.assertEqual(validate_rpc_evidence(value), value)

    def test_evidence_names_follow_the_selected_it_group(self):
        """证据文件名随所选 IT 组确定，未登记的 IT 直接拒绝。"""
        args = ['-Ppostgres-it,rpc-it', '-Dit.test=PythonCapabilitiesIT,RpcAuthIT', 'verify']
        self.assertEqual(evidence_names(args), [('it-evidence.json', 'python-capabilities'),
                                                ('rpc-auth-evidence.json', 'rpc-auth')])
        with self.assertRaises(ToolError):
            evidence_names(['-Ppostgres-it,rpc-it', '-Dit.test=PaperQueriesIT', 'verify'])

    def test_shape_and_counter_mutations_are_rejected(self):
        """字段增删、状态码、计数与摘要被篡改时一律拒绝。"""
        mutations = [
            lambda value: value.update(extra=1),
            lambda value: value.update(kind='other'),
            lambda value: value['http'][0].update(status=200),
            lambda value: value['http'][0].update(message='操作失败，请稍后重试。'),
            lambda value: value['http'].pop(),
            lambda value: value['rpc'].update(sessions_closed=4),
            lambda value: value['rpc'].update(cancels=2),
            lambda value: value['rpc'].update(calls=0),
            lambda value: value['rpc'].update(methods=['ListImportJobs', 'CancelImportJob']),
            lambda value: value['readback'].update(after_sha256='b' * 64),
            lambda value: value['readback'].update(before_sha256='short'),
            lambda value: value['readback']['tables'].update(import_jobs=0),
            lambda value: value['readback']['tables'].pop('papers'),
            lambda value: value['readback'].update(redis_keys_after='{"dbsize":2}'),
            lambda value: value['http'][0].update(message='127.0.0.1:18004 refused'),
        ]
        for index, mutate in enumerate(mutations):
            value = document()
            mutate(value)
            with self.subTest(index=index), self.assertRaises(ToolError):
                validate_rpc_evidence(value)

    def test_rpc_auth_must_not_carry_gateway_codes(self):
        """rpc-auth 证据不得携带网关错误码，且必须含未授权与未找到两条。"""
        value = document('rpc-auth')
        value['http'].append(dict(name='RPC_TIMEOUT', status=504, code='RPC_TIMEOUT',
                                  message=RPC_MESSAGES['RPC_TIMEOUT'], request_id=None))
        with self.assertRaises(ToolError):
            validate_rpc_evidence(value)
        value = document('rpc-auth')
        value['http'] = [item for item in value['http'] if item['code'] != 'RESOURCE_NOT_FOUND']
        with self.assertRaises(ToolError):
            validate_rpc_evidence(value)

    def test_non_integer_counters_are_rejected(self):
        """布尔等非整数计数不被接受。"""
        value = document()
        value['rpc']['calls'] = True
        with self.assertRaises(ToolError):
            validate_rpc_evidence(value)
        value = document()
        value['readback']['tables']['papers'] = True
        with self.assertRaises(ToolError):
            validate_rpc_evidence(copy.deepcopy(value))

    def test_failed_item_retry_code_has_a_real_422_evidence_path(self):
        value = document()
        value['http'].append(dict(name='TASK_NOT_RETRYABLE', status=422,
                                  code='TASK_NOT_RETRYABLE', message='Only failed items may be retried',
                                  request_id='req-item-retry'))
        self.assertEqual(validate_rpc_evidence(value), value)
        value['http'][-1]['status'] = 400
        with self.assertRaises(ToolError):
            validate_rpc_evidence(value)

    def test_batch_control_conflicts_admit_static_whitelisted_messages(self):
        """批次执行控制的 409 是静态审定文案，也要能通过证据校验。

        发现冲突带「Discovery is already terminal: <状态>」动态后缀，批次执行控制
        （start 未就绪 / resume 非暂停）是静态文案；两者都走 IDEMPOTENCY_CONFLICT，
        证据 schema 必须同时放行，否则真实 IT 证据会被自己的门禁拒掉。
        """
        for message in ('Discovery is already terminal: completed',
                        'Manifest is not ready; discovery must complete first',
                        'Only paused batches can resume'):
            with self.subTest(message=message):
                value = document()
                value['http'].append(dict(name='IDEMPOTENCY_CONFLICT', status=409,
                                          code='IDEMPOTENCY_CONFLICT', message=message,
                                          request_id='req-1'))
                self.assertEqual(validate_rpc_evidence(value), value)
        # 不在白名单、也不是终态前缀的文案仍然拒绝。
        value = document()
        value['http'].append(dict(name='IDEMPOTENCY_CONFLICT', status=409,
                                  code='IDEMPOTENCY_CONFLICT',
                                  message='Discovery is already terminal: bogus',
                                  request_id='req-1'))
        with self.assertRaises(ToolError):
            validate_rpc_evidence(value)
